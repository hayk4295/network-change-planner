# Network Change Planner

Check a local, already-approved change plan before a maintenance window. This
tool reads a JSON file, finds conflicts, and prints a checklist with affected
assets, expected impact, prerequisites, and rollback deadlines. It never
contacts devices, executes steps, or verifies or grants approvals.

Requires Python 3.10 or newer. No external dependencies.

```sh
python planner.py office-change.json
python planner.py office-change.json --json
python -m unittest -v
```

The fictional example has two changes on the same switch, with the second starting
only after the first ends. It should pass. CH-202 ends at 15:00 UTC and reserves
10 minutes for reversal, so its latest rollback start is 14:50 UTC.

Plan fields are illustrated in `office-change.json`. Use explicit UTC offsets
on timestamps and stable inventory IDs for assets. Asset matching is
case-insensitive but does not infer aliases. A single asset entry `"*"` means
site-wide impact. Dependencies are change IDs within the same file and must
finish before or exactly at the dependent change's start. Two windows that
only touch at an endpoint do not overlap. The rollback estimate must leave
some time in the window for change work; a human still needs to judge whether
the work fits.

Exit codes: **0** for no planning conflicts, **1** for a valid document with
planning conflicts, **2** for invalid input or I/O. Approval references and
impact descriptions are copied into the report verbatim; use approved sample
data and do not put credentials into plans.

## Try it

Copy `office-change.json` to `plan.local.json`. Move CH-202's start to
`2027-02-09T14:20:00Z`. Expect both a switch-window conflict and a prerequisite
timing conflict. Restore 14:30, then increase rollback to 30 minutes; see
which time reservation now blocks readiness.
