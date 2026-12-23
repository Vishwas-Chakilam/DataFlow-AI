"""Suggesting, previewing and building combined files."""

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from uuid import UUID

import polars as pl
import pytest

from luna_activities.supervisor import run_job
from luna_analysis import combine
from luna_domain.contracts import FileFormat, Limits
from luna_domain.errors import ErrorCode, LunaError
from luna_domain.joins import JoinPreview, JoinRecipe, JoinSuggestions, clash_name, likeness
from luna_platform import telemetry

ROOT = Path(__file__).resolve().parents[3]


def uid(n: int) -> str:
    return str(UUID(int=n + 1))


class Desk:
    """Files on disk and the three jobs, each in a fresh work folder like the real runner gives them."""

    def __init__(self, root: Path):
        self.root, self.count = root, 0

    def task(self, files: dict[str, str | bytes], recipe: dict | None = None, limits: Limits | None = None, sample: bool = False) -> combine.JoinTask:
        self.count += 1
        work = self.root / str(self.count)
        (work / "out").mkdir(parents=True)
        items = []
        for i, (label, content) in enumerate(files.items()):
            (work / f"raw{i}").write_bytes(content.encode() if isinstance(content, str) else content)
            items.append({"id": uid(i), "name": f"raw{i}", "label": label, "file_format": "parquet" if label.endswith(".parquet") else "csv"})
        return combine.JoinTask(work, items, JoinRecipe.model_validate(recipe) if recipe else None, limits or Limits(), sample)

    def preview(self, files, recipe, **kw) -> JoinPreview:
        return JoinPreview.model_validate(combine.preview(self.task(files, recipe, **kw)))

    def build(self, files, recipe, **kw) -> tuple[JoinPreview, pl.DataFrame]:
        task = self.task(files, recipe, **kw)
        result = JoinPreview.model_validate(combine.build(task))
        return result, pl.read_parquet(task.out / "combined.parquet")

    def suggest(self, files) -> JoinSuggestions:
        return JoinSuggestions.model_validate(combine.suggest(self.task(files)))


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def step(n: int, *keys: str, to: int = 0, **kw) -> dict:
    pairs = [k.split("=") for k in keys]
    return {"dataset_version_id": uid(n), "to": to, "keys": [{"left": p[0], "right": p[-1]} for p in pairs], **kw}


def recipe(*steps: dict) -> dict:
    return {"base": uid(0), "steps": list(steps)}


ORDERS = "order,cust,total\n1,007,10\n2, 8 ,20\n3,,30\n4,n/a,40\n5,99,50\n6,Ab,60\n"
CUSTOMERS = "cust,name\n7,Seven\n8,Eight\n,Blank\nN/A,Missing\nab,Letters\n"


# ---------------------------------------------------------------- what matches


def test_blanks_never_match_and_every_row_is_accounted_for(desk):
    result, table = desk.build({"orders.csv": ORDERS, "customers.csv": CUSTOMERS}, recipe(step(1, "cust")))
    s = result.steps[0]
    assert (s.rows_before, s.matched, s.unmatched, s.blank, s.rows_after) == (6, 1, 5, 2, 6)
    assert (s.added_rows, s.added_matched, s.added_unmatched, s.added_blank) == (5, 1, 4, 2)
    assert table.to_dict(as_series=False) == {
        "order": ["1", "2", "3", "4", "5", "6"], "cust": ["007", " 8 ", "", "n/a", "99", "Ab"], "total": ["10", "20", "30", "40", "50", "60"],
        "name": ["", "Eight", "", "", "", ""],
    }, "source text is kept as written, and a row without a match gets blanks"


@pytest.mark.parametrize(("compare", "names"), [
    ("exact", ["", "Eight", "", "", "", ""]), ("number", ["Seven", "Eight", "", "", "", ""]), ("case", ["", "Eight", "", "", "", "Letters"]),
])
def test_leading_zeros_and_case_count_unless_the_person_says_otherwise(desk, compare, names):
    _, table = desk.build({"orders.csv": ORDERS, "customers.csv": CUSTOMERS}, recipe(step(1, "cust", compare=compare)))
    assert table["name"].to_list() == names


def test_preview_says_what_other_ways_of_comparing_would_add(desk):
    result = desk.preview({"orders.csv": ORDERS, "customers.csv": CUSTOMERS}, recipe(step(1, "cust")))
    s = result.steps[0]
    assert (s.more_with_number, s.more_with_case, s.space_matches) == (1, 1, 1)
    assert sum("would match" in w for w in result.warnings) == 2 and any("spaces around" in w for w in result.warnings)


def test_numbers_are_compared_as_text_so_long_ones_stay_exact(desk):
    left = "k\n9007199254740993\n+5\n-0\n1.50\n1e3\n100\n0.0\n"
    right = "k,v\n9007199254740992,wrong\n5,five\n0,zero\n1.5,half\n1000,thousand\n1,one\n100.00,hundred\n"
    _, table = desk.build({"a.csv": left, "b.csv": right}, recipe(step(1, "k", compare="number")))
    assert table["v"].to_list() == ["", "five", "zero", "half", "", "hundred", "zero"]


def test_columns_of_different_types_match_by_their_text(desk, tmp_path):
    typed = tmp_path / "typed.parquet"
    pl.DataFrame({"id": [1, 2, None], "v": [1.5, 2.5, 3.5]}).write_parquet(typed)
    result, table = desk.build({"a.csv": "id,x\n1,a\n02,b\n", "t.parquet": typed.read_bytes()}, recipe(step(1, "id")))
    assert table["v"].to_list() == ["1.5", ""]
    assert result.steps[0].added_blank == 1


def test_several_columns_must_all_match(desk):
    prices = "shop,item,price\nN,1,10\nN,2,20\nS,1,30\nS,,40\n"
    result, table = desk.build({"sales.csv": "shop,item\nN,1\nS,1\nS,2\nS,\n", "prices.csv": prices}, recipe(step(1, "shop", "item")))
    assert table["price"].to_list() == ["10", "30", "", ""]
    assert (result.steps[0].blank, result.steps[0].added_blank) == (1, 1)


# ---------------------------------------------------------------- repeats


def test_repeats_in_the_added_file_multiply_rows_and_are_announced(desk):
    result, table = desk.build({"a.csv": "k,amount\n1,100\n2,50\n", "b.csv": "k,part\n1,x\n1,y\n1,z\n"}, recipe(step(1, "k")))
    s = result.steps[0]
    assert (s.repeats, s.extra_rows, s.most_matches, s.rows_after) == ("added", 2, 3, 4) and result.repeats_rows
    assert table["part"].to_list() == ["x", "y", "z", ""], "the order of both files is kept"
    assert any("more than once" in w for w in result.warnings)


def test_repeats_in_the_first_file_alone_add_nothing(desk):
    result = desk.preview({"a.csv": "k\n1\n1\n1\n", "b.csv": "k,v\n1,x\n"}, recipe(step(1, "k")))
    assert (result.steps[0].repeats, result.steps[0].extra_rows, result.rows, result.warnings) == ("none", 0, 3, [])


def test_repeats_on_both_sides_are_called_out(desk):
    files = {"a.csv": "k,i\n1,a\n1,b\n2,c\n", "b.csv": "k,v\n1,x\n1,y\n3,z\n"}
    result, table = desk.build(files, recipe(step(1, "k", keep="matching")))
    s = result.steps[0]
    assert (s.repeats, s.extra_rows, s.dropped, s.rows_after) == ("both", 2, 1, 4)
    assert "both a.csv and b.csv" in result.warnings[0]
    assert Counter(table.select("i", "v").rows()) == Counter([("a", "x"), ("a", "y"), ("b", "x"), ("b", "y")])


# ---------------------------------------------------------------- chains, names and limits


def test_three_files_in_a_chain(desk):
    files = {
        "items.csv": "item,product,price\n1,p1,5\n2,p2,6\n3,p9,7\n4,,8\n",
        "products.csv": "product,category,price\np1,toys,1\np2,,2\n",
        "names.csv": "category,english\ntoys,Toys\n",
    }
    result, table = desk.build(files, recipe(step(1, "product"), step(2, "category", to=1)))
    assert table.columns == ["item", "product", "price", "category", "price_from_products", "english"]
    assert table["english"].to_list() == ["Toys", "", "", ""]
    assert (result.steps[1].matched, result.steps[1].blank) == (1, 3), "a row that found no product has no category to look up"
    assert [(c.name, c.source) for c in result.left_out] == [("product", 1), ("category", 2)]
    assert [(s.rows_in_file, s.set_aside, s.rows) for s in result.sources] == [(4, 0, 4), (2, 0, 2), (1, 0, 1)]


def test_malformed_rows_are_counted_and_not_used(desk):
    rows = "".join(f"{i},v{i}\n" for i in range(40))
    result = desk.preview({"a.csv": "k,v\n" + rows + "broken\n", "b.csv": "k,w\n1,x\n"}, recipe(step(1, "k")))
    assert (result.sources[0].rows_in_file, result.sources[0].set_aside, result.rows) == (41, 1, 40)
    assert "malformed" in result.warnings[0]


def test_names_never_clash():
    assert clash_name("name", "Sellers list (new).csv", {"name"}) == "name_from_sellers_list_new"
    assert clash_name("name", "s.csv", {"name", "name_from_s"}) == "name_from_s_2"
    long = clash_name("n" * 200, "f" * 90 + ".csv", set())
    assert len(long) <= 200
    assert "__" not in clash_name("n", "a__status.csv", set())


def test_a_new_name_avoids_a_later_column(desk):
    files = {"a.csv": "k,x\n1,1\n", "b.csv": "k,x,x_from_b\n1,2,3\n"}
    _, table = desk.build(files, recipe(step(1, "k")))
    assert table.columns == ["k", "x", "x_from_b_2", "x_from_b"] and table.row(0) == ("1", "1", "2", "3")


def test_too_many_rows_are_refused_before_they_are_made(desk):
    many = "k\n" + "1\n" * 200
    files, plan = {"a.csv": many, "b.csv": many.replace("k", "k,v", 1).replace("1\n", "1,x\n")}, recipe(step(1, "k"))
    result = desk.preview(files, plan, limits=Limits(max_rows=1000), sample=True)
    assert result.rows == 40_000 and "40,000 rows" in result.refusal and "both" in result.warnings[0]
    with pytest.raises(LunaError) as caught:
        desk.build(files, plan, limits=Limits(max_rows=1000))
    assert caught.value.code == ErrorCode.LIMIT_EXCEEDED


@pytest.mark.parametrize(("limits", "says"), [(Limits(max_columns=2), "3 columns"), (Limits(max_expanded_bytes=45), "once unpacked")])
def test_width_and_size_limits(desk, limits, says):
    files = {"a.csv": "k,a\n1,xxxxxxxxxx\n1,yyyyyyyyyy\n", "b.csv": "k,b\n1,zzzzzzzzzz\n"}
    assert says in desk.preview(files, recipe(step(1, "k")), limits=limits).refusal


def test_nothing_left_is_refused(desk):
    assert "No row has a match" in desk.preview({"a.csv": "k\n1\n", "b.csv": "k,v\n2,x\n"}, recipe(step(1, "k", keep="matching"))).refusal


def test_size_is_counted_as_a_later_run_counts_it(desk):
    files = {"a.csv": "k,é\n1,ü\n2,b\n", "b.csv": "k,v\n1,xyz\n"}
    result, table = desk.build(files, recipe(step(1, "k")))
    assert result.expanded_bytes == sum(len(cell.encode()) + 1 for row in table.rows() for cell in row)


def test_a_combined_file_goes_through_the_normal_stages(desk, runner):
    task = desk.task({"orders.csv": ORDERS, "customers.csv": CUSTOMERS}, recipe(step(1, "cust")))
    combine.build(task)
    out = task.out / "combined.parquet"
    stages = runner.chain(out, "inspect", "profile", "standardize", file_format=FileFormat.PARQUET)
    assert stages["inspect"].result.rows.output == 6
    assert stages["standardize"].table.height == 6


def test_missing_columns_and_bad_recipes_are_refused(desk):
    with pytest.raises(LunaError) as caught:
        desk.preview({"a.csv": "k\n1\n", "b.csv": "k,v\n1,x\n"}, recipe(step(1, "k=gone")))
    assert caught.value.code == ErrorCode.COLUMN_NOT_FOUND
    for bad in (recipe(step(0, "k")), recipe(step(1, "k", to=1)), recipe(step(1, "k", "k=z")), recipe(*(step(i, "k") for i in range(1, 6))), recipe(step(1))):
        with pytest.raises(ValueError):
            JoinRecipe.model_validate(bad)


# ---------------------------------------------------------------- samples


def test_sample_rows_are_only_written_when_asked_for_and_stay_out_of_the_result(desk):
    files, plan = {"a.csv": "k,secret\n1,hunter2\n2,b\n", "b.csv": "k,v\n1," + "x" * 500 + "\n"}, recipe(step(1, "k"))
    quiet = desk.task(files, plan)
    assert "hunter2" not in json.dumps(combine.preview(quiet)) and not list(quiet.out.iterdir())
    shown = desk.task(files, plan, sample=True)
    assert "hunter2" not in json.dumps(combine.preview(shown))
    sample = json.loads((shown.out / "sample.json").read_text(encoding="utf-8"))
    assert sample["columns"] == ["k", "secret", "v"] and sample["rows"][0][1] == "hunter2" and len(sample["rows"][0][2]) == 121 and sample["rows"][1][2] == ""


# ---------------------------------------------------------------- suggestions


def shop_files() -> dict[str, str]:
    """Synthetic tables shaped like a marketplace export: sellers, products and category names."""
    categories = [f"categoria_{c}" for c in "abcdefghijklmnopqrstuvwxyz"]
    products = ["product_id,product_category_name,product_name_lenght,product_weight_g"]
    for i in range(600):
        category = "" if i % 60 == 0 else "sem_traducao" if i % 97 == 1 else categories[i % 26]
        products.append(f"{i * 2654435761 % 2**32:08x}{i:04x},{category},{20 + i % 40},{(1000 + i * 37) % 9000}")
    sellers = ["seller_id,seller_zip_code_prefix,seller_city,seller_state"]
    sellers += [f"{i * 40503 % 2**32:08x}ff{i:04x},{1000 + i * 37:05d},cidade {i % 50},{'SP' if i % 3 else 'RJ'}" for i in range(200)]
    names = ["\ufeffproduct_category_name,product_category_name_english"] + [f"{c},category {c[-1]}" for c in categories]
    return {"sellers.csv": "\n".join(sellers) + "\n", "products.csv": "\n".join(products) + "\n", "category_names.csv": "\n".join(names) + "\n"}


def test_the_marketplace_tables_connect_only_where_they_really_do(desk):
    found = desk.suggest(shop_files())
    assert [(str(s.left), str(s.right), s.keys[0].left, s.keys[0].right) for s in found.suggestions] == [
        (uid(1), uid(2), "product_category_name", "product_category_name")]
    best = found.suggestions[0]
    assert best.compare == "exact" and not best.repeats and 0.97 < best.matched_share < 1
    assert "of the “product_category_name” values in products.csv are found in category_names.csv." in best.reasons[0]
    assert any("10 rows of products.csv have no value there" in r for r in best.reasons)
    assert [str(i) for i in found.unconnected] == [uid(0)] and found.combined is None


def test_nothing_is_invented_when_nothing_fits(desk):
    found = desk.suggest({
        "a.csv": "id,score\n" + "".join(f"{i},{i % 7}\n" for i in range(50)), "b.csv": "id,level\n" + "".join(f"{i},{i % 5}\n" for i in range(50))})
    assert found.suggestions == [] and len(found.unconnected) == 2, "two columns called id, both counting from 0, prove nothing"


def test_a_file_name_can_complete_a_column_name(desk):
    found = desk.suggest({"orders.csv": "order,customer_id\n" + "".join(f"o{i},{i % 20}\n" for i in range(80)),
                          "customers.csv": "id,city\n" + "".join(f"{i},c{i}\n" for i in range(30))})
    assert [(s.keys[0].left, s.keys[0].right, str(s.left)) for s in found.suggestions] == [("customer_id", "id", uid(0))]


def test_a_link_that_needs_a_looser_comparison_says_so(desk):
    found = desk.suggest({"sales.csv": "shop_code,n\n" + "".join(f"{i % 30:04d},{i}\n" for i in range(90)), "shops.csv": "shop_code,town\n" + "".join(f"{i},t{i}\n" for i in range(30))})
    assert found.suggestions[0].compare == "number" and any("007 and 7" in r for r in found.suggestions[0].reasons)


def test_two_columns_together_and_three_files_in_one_recipe(desk):
    sales = "region,item,qty\n" + "".join(f"r{i % 4},sku{i % 9}x,{i}\n" for i in range(200))
    prices = "region,item,price\n" + "".join(f"r{r},sku{s}x,{r * s}\n" for r in range(4) for s in range(9))
    items = "item,colour\n" + "".join(f"sku{s}x,c{s}\n" for s in range(9))
    found = desk.suggest({"sales.csv": sales, "prices.csv": prices, "items.csv": items})
    pair = next(s for s in found.suggestions if str(s.left) == uid(0) and str(s.right) == uid(1))
    assert {k.left for k in pair.keys} == {"region", "item"}
    assert found.combined and str(found.combined.base) == uid(0) and len(found.combined.steps) == 2
    built, table = desk.build({"sales.csv": sales, "prices.csv": prices, "items.csv": items}, {
        "base": uid(0), "steps": sorted((s.model_dump(mode="json") for s in found.combined.steps), key=lambda s: s["dataset_version_id"])})
    assert built.rows == 200 and "" not in table["price"].to_list() + table["colour"].to_list()


def test_a_file_that_cannot_be_read_is_named_as_skipped(desk):
    found = desk.suggest({"a.csv": "k\n1\n", "b.csv": ""})
    assert [str(k) for k in found.skipped] == [uid(1)] and [str(i) for i in found.unconnected] == [uid(0)]


def test_likeness_of_names():
    assert likeness("sellerId", "seller_id") == 1.0
    assert likeness("id", "id") == 0.0
    assert likeness("seller_id", "id", "orders.csv", "sellers.csv") == 0.9
    assert likeness("customer_city", "city") == 0.6
    assert likeness("seller_name", "product_name") == 0.0


# ---------------------------------------------------------------- the real job process


async def test_the_sandboxed_job_builds_a_file(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(str(ROOT / p) for p in ("packages", "apps/worker")))
    monkeypatch.setattr(telemetry, "_telemetry", lambda: telemetry.Telemetry("worker", None, None))  # this test has no installation to ask for a collector
    (tmp_path / "raw0").write_text(ORDERS, encoding="utf-8")
    (tmp_path / "raw1").write_text(CUSTOMERS, encoding="utf-8")
    files = [{"id": uid(i), "name": f"raw{i}", "label": label, "file_format": "csv"} for i, label in enumerate(("orders.csv", "customers.csv"))]

    async def ignore(_fraction, _code):
        return None

    result, _ = await run_job("join_build", tmp_path, {"files": files, "recipe": recipe(step(1, "cust")), "limits": Limits().model_dump()},
                              timeout_seconds=60, memory_mb=768, on_progress=ignore)
    assert JoinPreview.model_validate(result).rows == 6 and pl.read_parquet(tmp_path / "out/combined.parquet").height == 6
