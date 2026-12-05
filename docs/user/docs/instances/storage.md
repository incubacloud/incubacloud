# Storage and the repositories an instance needs

The **Storage** card on an instance's **Overview** tab shows how much room the
instance takes: the size of its database and of its filestore, how each
changed in the last 30 days, and a chart of the last 90 days. **Details** opens
the evolution (90 days or 2 years), the ten largest tables and the modules
installed in the instance, each with the repository its code comes from.

Everyone who can see the instance can read the card. **Measure now** needs the
Consultant role or higher.

## When the panel measures

- **Every day**, for each deployed instance that runs. A stopped or sleeping
  instance is not woken up to be measured: its card keeps the last reading with
  its date, and **Measure now** says to start the instance first.
- **When you ask**, with **Measure now**, or with the `measure_instance_storage`
  tool of an [agent](../agents/index.md) or the assistant.
- **After a restore, a refresh or a move**, because the database was replaced.

A measurement is a background job that does not appear in the instance's job
list. If a job of yours is running on the instance, the measurement waits for
it to end, so it never delays a deploy or a rebuild.

## What it keeps, and for how long

| What | Kept |
| --- | --- |
| Every reading | 90 days |
| One reading a week | up to 2 years (730 days) |
| The modules and the table list | the latest reading only |

The chart needs one point a day for 90 days and one a week beyond that: finer
data for older months would only cost storage in the panel. The module list
describes the instance as it is today, so an older one is not worth keeping.

## Limits of a reading

The measurement reads the instance; it never changes it, and it is meant to be
unnoticeable in the server.

| Limit | Value | Why |
| --- | --- | --- |
| Database queries | 30 seconds each, and 5 seconds waiting for a lock | A table being rebuilt must not hold the reading, or make your own work wait. The reading is dropped and tried again the next day. |
| Filestore | 120 seconds, at the lowest CPU and disk priority | Counting files is the only costly step. With hundreds of thousands of files it may not finish: the database's size is still stored, and the card says the filestore took too long. |
| Tables listed | the 10 largest | The card is a pointer to what grows, not a catalogue. |
| Modules read | up to 5,000, and 512 KB of output in all | A bound so that a damaged or hostile database cannot fill the panel. A reading over the bound is refused as a whole. |
| Names | letters, digits and a few signs | Table and module names come from your database; an entry with any other name is left out, and the rest of the reading is stored. |

A reading that fails stores nothing and raises no alert. The card warns you
when the instance runs and its last reading is older than **3 days**, which is
three failed days in a row.

## Installed modules that no repository serves

Each module installed in the instance comes from the Odoo core, from the
instance's own private code or from one of its repository lines. The card
has two warnings about them, each with the list:

- **Not in the repositories.** Modules installed from a repository that the
  lines no longer serve: after **Refresh from production**, for example, when
  production has more modules than the staging's repositories. The next
  rebuild of that instance would fail. **Fit to installed** sits beside it.
- **No code in this instance.** Modules installed in the database whose code
  the instance does not have at all. No change of the lines can fit them: add
  the repository that holds them, or uninstall them in Odoo.

### The panel refuses a change that would cause it

Saving an instance's repositories (the **Repos** tab, **Sync** from the project,
the API and agents alike) is refused when the new lines would leave out a
module that is installed and that the current lines do serve. The message
names the modules with their repository and when the modules were last read:

> These changes leave out modules installed in this instance: web_responsive
> (web), sale_order_type (sale-workflow). Its next rebuild would fail.
> Uninstall them in Odoo first, or keep them in their repository.

Nothing is written when it refuses. Three things to know:

- Only what the change leaves out, and was not left out before, is refused.
  An instance that already has the problem can still save other changes.
- The decision uses the latest reading. An instance that was never measured,
  or whose database was just replaced, is not checked until it is measured.
- Odoo's own modules, private ones, those that exist only in the database and
  those with no code are never part of the rule. Enterprise is a line like any
  other.
- Another line serves a module only if its list names it. A pattern such as
  `web_*` covers modules of its own repository alone, as in `addons.yaml`, and
  a list that is `*` alone means all its modules.

When you move a module to a repository the instance already lists with all its
modules, the panel does not read that repository: rebuild first and read the
modules again. Naming the module in that repository's list does not do it,
because that list serves all its modules and naming only some leaves the rest
of those installed out. When the panel
cannot read the repository that replaces another, a private one it has no
access to for instance, name the modules in its line.

In the panel, from Project Manager up, the refusal also offers **Save anyway**
for an instance that cannot be read again: it asks once more, saves the lines
and records in the audit log who saved, the instance, the modules left out and
the reading it went by.

An agent that tries it with `update_instance` gets the same message and a
`coverage` field with the modules, the age of the reading and whether the
instance can be read again. Agents cannot save past it.

### Fit to installed

On the **Repos** tab, **Fit to installed** proposes, for each repository, the
list of the modules installed from it, so that the instance builds only what it
uses. It shows the difference per repository, you choose which to apply, and
the change goes through the same check as any other save and takes effect on
the next rebuild. A repository from which nothing is installed is offered for
removal, unchecked by default.

If the last reading is older than **10 minutes** it measures first: the
proposal and the check use the same reading, and a list from last night would
leave out what was installed today.

!!! warning "A shorter list is a promise"
    After fitting, Odoo only sees the modules listed. To install another one
    later, add it to its repository here first and rebuild. Bridge modules that
    install on their own no longer appear unless you list them.

## See also

- [Logs](logs.md)
- [Memory and resources](resources.md)
