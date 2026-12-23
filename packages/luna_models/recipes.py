"""Every model for tables of records: fit, predict and convert. Learned values come from the rows passed to `fit` only."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

import numpy as np
import onnx

os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read when the library loads; its official builds report usage to their maker otherwise
import onnxruntime as ort
from onnx import compose, helper, numpy_helper
from skl2onnx import to_onnx
from skl2onnx.common.data_types import FloatTensorType, StringTensorType
from sklearn.cluster import KMeans, MiniBatchKMeans
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.ensemble import (
    ExtraTreesClassifier,
    ExtraTreesRegressor,
    HistGradientBoostingClassifier,
    HistGradientBoostingRegressor,
    IsolationForest,
    RandomForestClassifier,
    RandomForestRegressor,
)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.mixture import GaussianMixture
from sklearn.neighbors import KNeighborsClassifier, KNeighborsRegressor, LocalOutlierFactor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from dataflow_model.features import MISSING
from dataflow_model.model import to_frame
from dataflow_model.network import Network, PreparedNetwork, Recurrent
from luna_domain.contracts import TaskType

from .leakage import frequent_categories

OPSET = 17
os.environ.setdefault("SKLEARN_OMP_WAIT_POLICY", "passive")  # saves scikit-learn a slow test at first use
SCALED = {"linear", "neighbors", "neural", "kmeans", "mixture", "hierarchy"}  # trees keep exact split points without scaling
LOOKUP_ROWS = 20_000  # nearest-neighbour models keep this many past records at most
Inputs = dict[str, np.ndarray]


@dataclass
class Fitted:
    recipe: str
    task: TaskType
    pipeline: Any  # Pipeline or PreparedNetwork
    categories: dict[str, list[str]]  # input name -> learned categories
    method: str = "predict"
    center: float = 0.0  # numeric outcomes are fitted on a standard scale
    scale: float = 1.0
    used_rows: int = 0

    def raw(self, inputs: Inputs) -> np.ndarray:
        """What the pipeline returns, before any scale or label is applied."""
        return np.asarray(getattr(self.pipeline, self.method)(to_frame(inputs)))

    def predict(self, inputs: Inputs) -> np.ndarray:
        """Chance of yes, one chance per category, or a number in the outcome's own unit."""
        raw = self.raw(inputs)
        if self.task is TaskType.BINARY:
            return raw[:, 1].astype(np.float64)
        return raw.astype(np.float64) if self.task is TaskType.MULTICLASS else raw.reshape(-1).astype(np.float64) * self.scale + self.center


def take(inputs: Inputs, index: np.ndarray) -> Inputs:
    return {name: values[index] for name, values in inputs.items()}


def _supervised(recipe: str, task: TaskType, seed: int, min_leaf: int, rows: int) -> Any:
    choose = task is not TaskType.REGRESSION
    if recipe == "baseline":
        return DummyClassifier(strategy="prior") if choose else DummyRegressor(strategy="median")
    if recipe == "linear":
        return LogisticRegression(max_iter=2000) if choose else Ridge(alpha=1.0)
    if recipe == "neighbors":
        near = {"n_neighbors": int(np.clip(np.sqrt(rows) / 2, 5, 50)), "algorithm": "brute"}
        return KNeighborsClassifier(**near) if choose else KNeighborsRegressor(**near)
    if recipe == "boosting":
        small_steps = {"max_iter": 150, "learning_rate": 0.06, "max_leaf_nodes": 15, "min_samples_leaf": max(20, min_leaf),
                       "l2_regularization": 1.0, "early_stopping": False, "random_state": seed}
        return HistGradientBoostingClassifier(**small_steps) if choose else HistGradientBoostingRegressor(**small_steps)
    if recipe == "neural":
        from .networks import NetworkTrainer

        return NetworkTrainer("classes" if choose else "value", seed)
    kind = {("forest", True): RandomForestClassifier, ("forest", False): RandomForestRegressor,
            ("extra_trees", True): ExtraTreesClassifier, ("extra_trees", False): ExtraTreesRegressor}[recipe, choose]
    return kind(n_estimators=200, max_depth=10, min_samples_leaf=min_leaf, max_features="sqrt" if choose else 0.5, random_state=seed, n_jobs=2)


def preparation(inputs: Inputs, scaled: bool, min_count: int) -> tuple[ColumnTransformer, dict[str, list[str]]]:
    numeric = [n for n, v in inputs.items() if v.dtype != object]
    text = [n for n, v in inputs.items() if v.dtype == object]
    categories = {n: frequent_categories(inputs[n][:, 0], min_count) for n in text}
    steps = []
    if numeric:
        number = [("impute", SimpleImputer(strategy="median", keep_empty_features=True))]
        if scaled:
            number.append(("scale", StandardScaler()))
        steps.append(("numbers", Pipeline(number), numeric))
    if text:
        known = [np.array([MISSING, *categories[n]], dtype=object) for n in text]
        steps.append(("categories", OneHotEncoder(categories=known, handle_unknown="ignore", sparse_output=False), text))
    return ColumnTransformer(steps), categories


def blocks(prepare: ColumnTransformer) -> list[int]:
    """How many prepared columns belong to each category field; numbers come before them."""
    encoder = prepare.named_transformers_.get("categories")
    return [len(c) for c in encoder.categories_] if encoder is not None else []


def _finished(pipeline: Pipeline) -> Any:
    """Keep only what a download needs."""
    prepare, estimator = pipeline.steps[0][1], pipeline.steps[-1][1]
    if hasattr(estimator, "trained"):  # the plain arrays of a PyTorch network
        return PreparedNetwork(prepare, estimator.trained)
    if hasattr(estimator, "n_jobs"):  # threads add up trees in varying order, which would change the last digits
        estimator.n_jobs = 1
    return pipeline


def fit(recipe: str, inputs: Inputs, y: np.ndarray, task: TaskType, seed: int, min_count: int) -> Fitted:
    if recipe == "neighbors" and len(y) > LOOKUP_ROWS:
        keep = np.sort(np.random.default_rng(seed).choice(len(y), LOOKUP_ROWS, replace=False))
        inputs, y = take(inputs, keep), y[keep]
    prepare, categories = preparation(inputs, recipe in SCALED, min_count)
    estimator = _supervised(recipe, task, seed, max(10, min_count), len(y))
    center, scale = (float(y.mean()), float(y.std()) or 1.0) if task is TaskType.REGRESSION else (0.0, 1.0)
    target = (y - center) / scale if task is TaskType.REGRESSION else y.astype(int)
    pipeline = Pipeline([("prepare", prepare), ("model", estimator)])
    if recipe == "neural":
        prepared = prepare.fit_transform(to_frame(inputs))
        estimator.fit(prepared, target, blocks(prepare))
    else:
        pipeline.fit(to_frame(inputs), target)
    return Fitted(recipe, task, _finished(pipeline), categories, "predict" if task is TaskType.REGRESSION else "predict_proba", center, scale, len(y))


# --- without an outcome -------------------------------------------------------------------


def _centres(points: np.ndarray, labels: np.ndarray, count: int) -> KMeans:
    """Groups found another way, kept as their centres, so a new record can join the nearest one."""
    centres = np.stack([points[labels == g].mean(axis=0) for g in range(count)])
    return KMeans(count, init=centres, n_init=1).fit(centres)


def _largest_first(model: Any, points: np.ndarray) -> None:
    """Group 1 is the largest, whatever order the method found them in."""
    names = ("weights_", "means_", "covariances_", "precisions_", "precisions_cholesky_") if isinstance(model, GaussianMixture) else ("cluster_centers_",)
    count = len(getattr(model, names[0]))
    order = np.argsort(-np.bincount(model.predict(points), minlength=count), kind="stable")
    for name in names:
        setattr(model, name, getattr(model, name)[order].copy())
    if hasattr(model, "labels_"):
        del model.labels_  # one number per training record; not needed to place new ones


def fit_groups(recipe: str, inputs: Inputs, count: int, seed: int, min_count: int) -> Fitted:
    prepare, categories = preparation(inputs, True, min_count)
    prepared = prepare.fit_transform(to_frame(inputs))
    points = np.asarray(prepared, dtype=np.float64)
    if recipe == "kmeans":
        model = (KMeans if len(points) <= 50_000 else MiniBatchKMeans)(count, n_init=5, random_state=seed).fit(points)
    elif recipe == "mixture":
        model = GaussianMixture(count, covariance_type="diag", reg_covar=1e-2, n_init=2, random_state=seed).fit(points)
    else:
        from scipy.cluster.hierarchy import fcluster, linkage

        sample = points if len(points) <= 5000 else points[np.sort(np.random.default_rng(seed).choice(len(points), 5000, replace=False))]
        model = _centres(sample, fcluster(linkage(sample, "ward"), count, "maxclust") - 1, count)
    _largest_first(model, points)
    if hasattr(model, "cluster_centers_"):  # k-means refuses records of another precision than its centres
        model.cluster_centers_ = model.cluster_centers_.astype(prepared.dtype)
    return Fitted(recipe, TaskType.GROUPS, Pipeline([("prepare", prepare), ("model", model)]), categories, used_rows=len(points))


def fit_unusual(recipe: str, inputs: Inputs, seed: int, min_count: int) -> Fitted:
    rows = len(next(iter(inputs.values())))
    if recipe == "neighbors" and rows > LOOKUP_ROWS:
        inputs = take(inputs, np.sort(np.random.default_rng(seed).choice(rows, LOOKUP_ROWS, replace=False)))
        rows = LOOKUP_ROWS
    prepare, categories = preparation(inputs, recipe in SCALED, min_count)
    points = np.asarray(prepare.fit_transform(to_frame(inputs)))
    if recipe == "isolation":
        model: Any = IsolationForest(n_estimators=200, max_samples=min(512, rows), random_state=seed, n_jobs=2).fit(points)
    elif recipe == "neighbors":
        model = LocalOutlierFactor(n_neighbors=min(20, rows - 1), novelty=True, algorithm="brute").fit(points)
    else:
        from .networks import NetworkTrainer

        model = NetworkTrainer("rebuild", seed)
        model.fit(points, points, blocks(prepare))
    pipeline = Pipeline([("prepare", prepare), ("model", model)])
    return Fitted(recipe, TaskType.UNUSUAL, _finished(pipeline), categories, "predict" if recipe == "neural" else "decision_function", used_rows=rows)


# --- conversion ----------------------------------------------------------------------------


def _network_graph(network: Network, width: int) -> onnx.ModelProto:
    nodes, weights, at = [], [], "x"
    for i, (weight, bias) in enumerate(network.layers):
        weights += [numpy_helper.from_array(weight.astype(np.float32), f"w{i}"), numpy_helper.from_array(bias.astype(np.float32), f"b{i}")]
        nodes += [helper.make_node("MatMul", [at, f"w{i}"], [f"m{i}"]), helper.make_node("Add", [f"m{i}", f"b{i}"], [f"a{i}"])]
        at = f"a{i}"
        if i < len(network.layers) - 1:
            nodes.append(helper.make_node("Relu", [at], [f"r{i}"]))
            at = f"r{i}"
    if network.head == "classes":
        nodes.append(helper.make_node("Softmax", [at], ["answer"], axis=1))
    elif network.head == "rebuild":
        nodes += [helper.make_node("Sub", [at, "x"], ["gap"]), helper.make_node("Mul", ["gap", "gap"], ["square"]),
                  helper.make_node("ReduceMean", ["square"], ["answer"], axes=[1], keepdims=0)]
    else:
        nodes.append(helper.make_node("Identity", [at], ["answer"]))
    return _graph(nodes, weights, width, [None] if network.head == "rebuild" else [None, network.layers[-1][0].shape[1]])


def _recurrent_graph(network: Recurrent, width: int) -> onnx.ModelProto:
    """ONNX orders the gates update, reset, new; the arrays hold reset, update, new."""
    inner, inner_bias, again, again_bias = network.gates
    size = inner.shape[0] // 3

    def order(a: np.ndarray) -> np.ndarray:
        return np.concatenate([a[size : 2 * size], a[:size], a[2 * size :]])[None].astype(np.float32)

    flat = network.steps * network.channels
    integers = {"zero": [0], "cut": [flat], "end": [width], "one": [1], "shape": [-1, network.steps, network.channels]}
    weights = [numpy_helper.from_array(np.array(v, dtype=np.int64), k) for k, v in integers.items()]
    weights += [numpy_helper.from_array(a, n) for n, a in (
        ("W", order(inner)), ("R", order(again)), ("B", np.concatenate([order(inner_bias), order(again_bias)], axis=1)),
        ("dense", network.dense[0].astype(np.float32)), ("bias", network.dense[1].astype(np.float32)),
    )]
    make = helper.make_node
    nodes = [
        make("Slice", ["x", "zero", "cut", "one"], ["past"]), make("Slice", ["x", "cut", "end", "one"], ["extra"]),
        make("Reshape", ["past", "shape"], ["window"]), make("Transpose", ["window"], ["steps"], perm=[1, 0, 2]),
        make("GRU", ["steps", "W", "R", "B"], ["", "last"], hidden_size=size, linear_before_reset=1),
        make("Squeeze", ["last", "zero"], ["state"]), make("Concat", ["state", "extra"], ["joined"], axis=1),
        make("MatMul", ["joined", "dense"], ["scaled"]), make("Add", ["scaled", "bias"], ["answer"]),
    ]
    return _graph(nodes, weights, width, [None, 1])


def _isolation_graph(forest: IsolationForest, width: int) -> onnx.ModelProto:
    """Each leaf holds how many questions it took to single a record out. skl2onnx needs over a minute for the same graph."""
    from sklearn.ensemble._iforest import _average_path_length

    parts: dict[str, list] = {k: [] for k in ("treeids", "nodeids", "featureids", "values", "modes", "truenodeids", "falsenodeids")}
    leaves: dict[str, list] = {k: [] for k in ("treeids", "nodeids", "ids", "weights")}
    for number, tree in enumerate(e.tree_ for e in forest.estimators_):
        leaf = tree.children_left == -1
        cut = tree.threshold.astype(np.float32)
        cut = np.where(cut > tree.threshold, np.nextafter(cut, np.float32(-np.inf)), cut)  # inputs are compared as float32
        depth = np.zeros(tree.node_count)
        for node in np.flatnonzero(~leaf):  # parents always come before their children
            depth[[tree.children_left[node], tree.children_right[node]]] = depth[node] + 1
        ends = np.flatnonzero(leaf)
        for key, value in (("treeids", np.full(tree.node_count, number)), ("nodeids", np.arange(tree.node_count)), ("featureids", np.where(leaf, 0, tree.feature)),
                           ("values", np.where(leaf, 0, cut)), ("modes", np.where(leaf, "LEAF", "BRANCH_LEQ")),
                           ("truenodeids", np.where(leaf, 0, tree.children_left)), ("falsenodeids", np.where(leaf, 0, tree.children_right))):
            parts[key] += value.tolist()
        for key, value in (("treeids", np.full(len(ends), number)), ("nodeids", ends), ("ids", np.zeros(len(ends), dtype=int)),
                           ("weights", depth[ends] + _average_path_length(tree.n_node_samples[ends]))):
            leaves[key] += value.tolist()
    usual = len(forest.estimators_) * float(_average_path_length(np.array([forest.max_samples_]))[0])
    names = {"nodes_" + k: v for k, v in parts.items()} | {"target_" + k: v for k, v in leaves.items()}
    weights = [numpy_helper.from_array(np.array(v, dtype=np.float32), k) for k, v in (("usual", [-usual]), ("two", [2.0]), ("offset", [-forest.offset_]))]
    make = helper.make_node
    nodes = [make("TreeEnsembleRegressor", ["x"], ["questions"], domain="ai.onnx.ml", n_targets=1, **names), make("Div", ["questions", "usual"], ["power"]),
             make("Pow", ["two", "power"], ["alone"]), make("Neg", ["alone"], ["score"]), make("Add", ["score", "offset"], ["answer"])]
    return _graph(nodes, weights, width, [None, 1])


def _graph(nodes: list, weights: list, width: int, shape: list[int | None]) -> onnx.ModelProto:
    kind = onnx.TensorProto.FLOAT
    graph = helper.make_graph(nodes, "network", [helper.make_tensor_value_info("x", kind, [None, width])],
                              [helper.make_tensor_value_info("answer", kind, shape)], weights)
    return helper.make_model(graph, opset_imports=[helper.make_opsetid("", OPSET), helper.make_opsetid("ai.onnx.ml", 3)], ir_version=8)


def _bytes(model: onnx.ModelProto) -> bytes:
    # The converter lists these in set order, which changes with Python's hash seed.
    versions = sorted({(o.domain, o.version) for o in model.opset_import})
    del model.opset_import[:]
    for domain, number in versions:
        model.opset_import.add(domain=domain, version=number)
    return model.SerializeToString(deterministic=True)


def convert(fitted: Fitted, inputs: Inputs) -> tuple[bytes, str]:
    """ONNX bytes and the name of the output that holds the prediction."""
    types = [(n, (StringTensorType if v.dtype == object else FloatTensorType)([None, 1])) for n, v in inputs.items()]
    last = fitted.pipeline.steps[-1][1]
    if isinstance(last, Network | IsolationForest):
        first = to_onnx(fitted.pipeline.steps[0][1], initial_types=types, target_opset={"": OPSET, "ai.onnx.ml": 3}, name="prepare")
        first.ir_version = 8
        for item in first.opset_import:  # the operators used here did not change between these versions
            item.version = 3 if item.domain == "ai.onnx.ml" else item.version
        if not any(item.domain == "ai.onnx.ml" for item in first.opset_import):
            first.opset_import.add(domain="ai.onnx.ml", version=3)
        second = _network_graph(last, last.layers[0][0].shape[0]) if isinstance(last, Network) else _isolation_graph(last, last.n_features_in_)
        whole = compose.merge_models(first, compose.add_prefix(second, "net_"), io_map=[(first.graph.output[0].name, "net_x")])
        return _bytes(whole), "net_answer"
    options = {id(last): {"zipmap": False}} if fitted.method == "predict_proba" else None
    model = to_onnx(fitted.pipeline, initial_types=types, target_opset={"": OPSET, "ai.onnx.ml": 3}, options=options, name="model")
    names = [o.name for o in model.graph.output]
    return _bytes(model), names[0] if fitted.task is TaskType.GROUPS else names[-1]


def convert_window(model: Any, width: int) -> tuple[bytes, str]:
    """A forecaster that takes one table of numbers."""
    if isinstance(model, Recurrent):
        return _bytes(_recurrent_graph(model, width)), "answer"
    converted = to_onnx(model, initial_types=[("x", FloatTensorType([None, width]))], target_opset={"": OPSET, "ai.onnx.ml": 3}, name="model")
    return _bytes(converted), converted.graph.output[-1].name


def session(body: bytes) -> ort.InferenceSession:
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.log_severity_level = 3
    return ort.InferenceSession(body, sess_options=options, providers=["CPUExecutionProvider"])


def onnx_difference(body: bytes, output: str, fitted: Fitted, inputs: Inputs) -> float:
    """Largest difference from the fitted pipeline, before the outcome's scale is restored."""
    running = session(body)
    got = running.run([output], {i.name: inputs[i.name] for i in running.get_inputs()})[0]
    want = fitted.raw(inputs).astype(np.float64)
    return float(np.max(np.abs(got.astype(np.float64).reshape(want.shape) - want)))


