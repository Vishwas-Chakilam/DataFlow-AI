# Memory, skills and plugins

Your admin sets these up. Everyone in the organization uses them.

| | What it is | Who changes it |
|---|---|---|
| **Memory** | What Luna learned from finished runs, and notes people added | Everyone but viewers can add, correct and delete. Developers and admins can clear a project. An admin turns it on or off and chooses where it is searched |
| **Skills** | Written instructions that teach Luna how you work | Admin |
| **Plugins** | One file with a skill, preset options and sometimes a workflow | Admin |

## Memory

After every finished run Luna saves how the file is laid out, what you declared, the problems it found, the stages it chose and how the result compares with the baseline. The next time a similar file arrives, it uses this to explain its plan and to point out what you declared last time. It never declares anything for you.

- **Read it:** open **Memory**. Select an entry to see which runs it comes from and where it was used. A run's plan lists the memories Luna looked at, and which of them a reason in the plan rests on. When you have already declared everything again, it usually uses none.
- **Correct it:** select the entry, then **Correct**. Plans no longer use a fact that someone corrected.
- **Add a note:** for something no file can tell, such as "An empty discount means no discount was given". Leave out names and values from the data. Choose the file the note is about, and it is deleted with that file. Without a file it is kept until someone deletes it.
- **Delete it:** one at a time, or all of a project's. Deleting a file also deletes everything learned from it.

What Luna saves from runs never holds rows, values from your data or file names. It does hold column names. A note is refused when it repeats one of the common values that a file's profile shows, or looks like an address, a date or a long number. Other values cannot be recognized, so read a note before you save it.

A project keeps up to 200 memories and an organization 2,000. The Memory page warns before that is reached. Then the oldest are deleted first, and notes last.

## Skills

A skill has a name, a description that says when to use it, and instructions in Markdown. **Add a skill** can start from an example. **Import** takes a `SKILL.md`, or a zip of one skill folder in the open Agent Skills format. Scripts are refused.

Skills work only when your organization allows an outside planning model, because Luna's built-in rules cannot read text. The model's provider then receives the skill's text. A skill is advice: it cannot change your organization's rules or skip a check.

When you start a run, step 4 lets you choose which skills Luna may use.

## Plugins

A plugin changes the settings of stages for every run that Luna plans, and works with the built-in rules too. **Plugins** lists what a preset may change. Settings that protect people can only be made stricter.

Nothing in a plugin runs. A file with code, commands or unknown fields is refused.

## Search memories with Qdrant or Pinecone

An admin can choose this under **Settings**, **Memory**. The text of every memory stays in DataFlowAI. The other store receives a list of numbers for each memory and random IDs, and the page shows that statement before anything is sent. The current search keeps working while the new store fills. If the store stops answering, the built-in search takes over and the page says so. Memories you delete are removed there too; until that is done, the Memory page shows how many are left.
