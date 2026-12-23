# Analyst walkthrough

From a raw file to charts, a report and, if you want one, a model you can use yourself. No knowledge of statistics is needed.

The steps use a sample file with invoices. The companies in it are invented. Ask whoever runs DataFlowAI for the address, and for the sample files if you want to follow along. They can set up a trial with [Start](../../README.md#start) and create the samples with `uv run python tests/fixtures/generate.py`.

## 1. Sign in and add a file

1. An admin of your organization sends you an invitation link. Open it, enter your name and choose a password with at least 12 characters, then choose **Join**. The link works once, for 7 days. After that you sign in with your email and password. If your organization uses its own sign-in service, you use your company account instead and need no link.
2. If your organization has no project yet, choose **Create a project**. If it has, pick one at the top of the menu, or add one with the **+** beside its name. A project keeps files and results that belong together.
3. Open **Data** and drop `invoices.csv` on the page, or use **choose a file** there.

The file shows **Checking** while it is scanned for malware and read. It is ready when it shows **Ready** and **Malware scan: clean**. If it shows **Not accepted**, the reason is beside it. The original is never changed.

From here you have three choices:

- **Describe this data** needs no answers from you. You get cleaned data, a quality report and charts, but no predictions.
- **Set up a run** lets you say what a row means and what you want to predict.
- **Build models** shows what the data can predict and lets you pick the models yourself. See [section 6](#6-train-the-models-you-choose).

A run is one complete analysis of one file.

### Bring data in from another system

If an admin has connected a database, a storage bucket or a web address, you do not need a file. Under **Imports** on the project page, choose **Import data**, pick the connection and the table, and say whether later imports should bring all rows or only new ones. **Import now** repeats an import. If your source is not in the list, ask an admin to add it.

### Put several files together

With two or more files in a project, **Combine files** on the **Data** page joins them, for example orders with customers. Say which columns match, then choose **Preview the result**. The preview tells you if rows would be repeated or lost before anything is made. **Make the combined file** adds the result as a file of its own; the originals stay as they are.

## 2. Set up a run

Choose **Set up a run**. It has four steps: the data, what one event is, the goal, and who plans the stages. Give these answers for the sample. Each one changes what the software is allowed to do.

| Question | Answer for the sample | Why it is asked |
|---|---|---|
| Column that identifies one event | `event_id` | Without it, repeated rows are counted but never merged. |
| Column that orders repeats | `ingested_at` | Decides which repeat is kept. |
| Day and month order | Day first, for `issue_date` and `due_date` | 04/12/2025 can be two dates. If you do not say, it is left empty, not guessed. |
| Goal | Describe it and predict an outcome | |
| What kind of outcome is it? | Yes or no | The other choice is an amount. |
| Outcome to predict | `late_payment` | |
| One prediction is about | one issued invoice | |
| Value that means yes | `yes` | |
| When the prediction is made | `issue_date` | The newest records by this date are kept aside to test the model. |
| Days until the outcome is known | 90 | Very recent records have no settled outcome yet. |
| Fields known at that moment | `region`, `industry`, `channel`, `issue_date`, `due_date`, `payment_terms_days`, `amount`, `prior_late_count` | A field filled in later makes a model look good and then fail in use. Leave `closed_date` and `days_late` out. |
| Related records share | `customer_id` | Keeps one customer's invoices together when the model is tested. |
| Which mistake is worse? | Missing a “yes”: 3. A false alarm: 1. | Sets how careful the yes-or-no decision is. |

In the last step you can leave the planning to Luna, the built-in assistant, or choose a workflow that a colleague has published.

Choose **Start the run**. You can close the page. The run continues, and the page catches up when you return.

## 3. Follow the run

**Plan** shows each stage as it finishes. Luna picks the stages; **Why this plan** gives the reason for each choice. Select a stage to see its settings and row counts. **Timeline** shows how long each stage waited and worked, and what happened after a failure. **Activity** lists everything that happened, in order. You can **Pause**, **Resume** or **Stop** the run.

Sometimes a run waits for a person, for example when a field the model needs is mostly empty. A reviewer or an admin sees what each decision will do and chooses. If nobody decides in time, the stages that depend on the decision are left out and the rest still finish.

## 4. Read the results

Open **Results**.

| Tab | What it answers |
|---|---|
| Overview | What came out, and where did every row go? In the sample: 2,535 rows in the file, 2,391 in the results, 120 repeats merged, 18 held back because they contradict each other, 6 unreadable |
| Data quality | What was changed, what is missing, and why? Rows that were held back are kept in a file. Nothing is deleted. |
| Findings | What patterns are there? Each chart says how many records it is based on and can be shown as a table. Two things that go together are not always cause and effect. |
| Model | Are the predictions better than a simple guess? The model is tested on records it has never seen. |
| Downloads | What can I take away? |

On the **Model** tab, the word **baseline** means that simple guess. A model that does not beat it is not released, unless your organization allows that. The page then says so, and everything else in the results still stands. Read **Know before you use them** before you rely on a model.

### Keep charts on a dashboard

Choose **Dashboard** beside a chart to put it on a dashboard. **Dashboards** in the menu lists them all. Each chart says which file and version it shows, and is worked out again when a new run of that data finishes. **Edit** changes the order and the headings, and **Report** opens a page made for printing or saving as PDF.

## Ask Luna at any time

Once there is a project, **Ask Luna** is the first page after you sign in. Type a question in your own words, or start with one of the suggestions, which come from your own columns and results. You can add a file there as well. In a finished run, **Ask Luna about this** starts with that run.

- Luna shows each step while it works. **Based on** lists links to the results behind the answer. Open one to check a figure.
- Tables and charts in an answer are worked out from your data. Small groups are hidden, as everywhere else.
- If a figure in the text appears in no result, the page tells you so. Check it before you use it.
- Luna never starts, stops or saves an analysis by itself. It shows a card that says exactly what would happen, and you confirm it or choose **No, thanks**. It never takes a reviewer's decision.
- Only you can see your conversations. Deleting a file also removes the answers that were based on it.

Luna can be wrong. Check the results it links to before you decide something important.

If the page says that no model is connected, an admin can connect one under **Settings**. Runs, results and predictions work without one.

## 5. Use the model on your own machine

You need permission to download models. The first set-up is easier with someone who has used Python before.

In **Downloads**, download a model and unzip it. It needs Python 3.12. Only the installation step uses a network; the predictions themselves are made offline. The model is a Python pickle file, and opening a pickle runs code, so open only files that come from people you trust.

Linux or macOS:

```
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python predict.py --check
.venv/bin/python predict.py input.csv -o predictions.csv
```

Windows:

```
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python predict.py --check
.venv\Scripts\python predict.py input.csv -o predictions.csv
```

`--check` confirms that the model gives the same answers here as when it was tested. Try the sample `invoices_new.csv` in place of `input.csv`. For each row, the result has a probability and a prediction, and notes about anything that could not be read. If you predict an amount, it has the amount instead. The `README.md` in the download also covers notebooks and an API. `REASONS.md` says how good the model is and when not to use it.

## 6. Train the models you choose

Luna trains one model when you state what to predict. To pick for yourself, open **Models**.

1. Choose the data, then **See what it can predict**. DataFlowAI measures every column and lists what the data can support: a yes or no, a category, an amount, a forecast, similar records or unusual ones. Each goal says why it fits and what is risky.
2. Under a goal, choose **Choose models**, then one or several of them. Answer the few questions shown, such as which mistake is worse.
3. Choose **Train this model**, or **Train 3 models** if you picked three. Each model shows its own progress, and one that fails does not stop the others.
4. Compare them. Each says in plain words how often it was right, how that compares with having no model, what it pays attention to, where it is weak and when not to use it. Download any that passed.

## 7. Repeat it next month

1. Open the finished run and choose **Run again on a new file**.
2. Add `invoices_next.csv`. Your earlier answers are already filled in. If a column was renamed, you are asked what to use instead.
3. Leave **Compare the results with the earlier run** ticked and start.

The new run has a **Changes** tab: rows, totals, missing values and test results beside the earlier ones.

### Let it repeat by itself

Under **Automatic runs** on the project page, choose **New automatic run**. Say which data to use and what to do, then when to start: **On a schedule** or **When data arrives**. Developers and admins can also let another system start it.

An automatic run works with your permissions. It skips a turn if the last run is still going, and pauses after three failures in a row. **History** shows every turn and, if nothing ran, the reason. You can **Pause** and **Resume** it, or use **Run now**.

## 8. Share and reuse

- **Share a result:** in **Downloads**, choose **Save** beside a file. It appears under **Settings**, in **Organization artifacts**, for colleagues who are allowed to open it.
- **Keep a plan:** open a finished run, choose **Keep as a workflow**, adjust its stages, and choose **Publish**. Each publication is a fixed revision, so earlier runs never change.
- **Let Luna remember:** after a finished run, Luna keeps what it learned about the file, such as its columns and the problems it found, and uses that for the next similar file. It keeps no rows and no values from your data. Under **Memory** you can read, correct and delete these entries, or choose **Add a note**.
- **Use what your organization knows:** admins can add **Skills**, which are written instructions for Luna, and **Plugins**, which are ready-made settings. Both are there for everyone to read. Skills take effect only when a language model plans the runs; the built-in planner cannot read them.

More about the last two is in [memory, skills and plugins](memory-skills-plugins.md).

## What each role can do

| Role | Can |
|---|---|
| Viewer | Read results, memory, skills and plugins |
| Analyst | Also add and import data, start and stop runs, edit workflows, set up automatic runs, and add, correct or delete memories |
| Reviewer | Also decide open reviews and read the audit log |
| Developer | Does what an analyst does, and can also watch the system under **System**, read the audit log, and let other systems start runs |
| Admin | All of this, and also invites people and sets up connections, skills, plugins, memory, the language model and the organization's rules |

Seeing raw rows and downloading models are separate permissions, so a role alone does not grant them. If something is missing on your screen, ask an admin.

## Good to know

- **Files:** CSV and other delimited text, Excel, JSON, Parquet and several more, also packed. [The full list](../../README.md#files-it-reads) is in the README. Up to 100 MB, 2,000,000 rows and 500 columns, one table per file. For an Excel file, the arrow beside the file shows which sheet was used.
- **Deleting a file** also deletes everything made from it, including what Luna learned from it. A copy someone already downloaded is out of reach.
- **Forgot your password?** Ask an admin for a new link. DataFlowAI sends no email.
- **Do not use a model as the only basis for a decision about a person,** and compare its predictions with real outcomes regularly.
