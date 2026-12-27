# Bench v21: everyday use (staged)

Status: **staged, datagen half only.** `generate -bench-version 21` works for
audits and rehearsal. Nothing scores it, no validator advertises it, and v2
through v20 are byte-identical. It must not be activated until the conditions
at the end of this page are met.

## Why

DittoBench should reward agents that make Ditto better for the people who use
it. Through v20 the memory half drifted toward an exam: long lookups over case
files with coined field names, written to defeat shortcuts. We compared the
shape of v20 with aggregate, count-only measurements of real use. No message
text was read or copied for this work, and the figures are not published here.

| | Real use | v20 | v21 |
|---|---|---|---|
| Length of a request | Usually one short sentence | Usually two or three | Shorter; nearly half are one short sentence |
| How it leans on memory | Expects Ditto to know the background; seldom asks it to look something up | Asks for a stored value by a precise description | Adds tasks that need a stored fact without saying so |
| Stored replies | Full answers | One-line acknowledgements | Full answers in the everyday threads |
| Misspellings | A minority of messages | 70% of surfaces | 30% of surfaces |
| Tools | Web search and reading pages lead; many turns need none | Connectors lead | More web and no-tool requests, fewer connector ones |

## What changes

The run size stays 50 tool and 125 memory cases.

**Memory: 40 everyday cases** (`universe/v21_everyday.go`), from seven families:

| Family | What it asks |
|---|---|
| `plain-fact` | One personal fact mentioned in passing |
| `use-in-task` | A small writing task that is only right if a stored fact is used |
| `pick-up` | What a short back-and-forth settled on |
| `you-said` | Something the assistant suggested, stored only in its reply |
| `short-correction` | A clipped fix ("no wait, thursday") whose subject is in the turn before |
| `work-state` | Where a coding or work problem stands |
| `saved-link` | A link or file shared earlier |

They take the slots of the case-file programs (business 16 to 4, personal 8 to
0), record-convention arithmetic (4 to 0) and the v19 shortcut breakers (16 to
0). The v20 breakers, abstention, corrections, injection and isolation stay.

Every topic is synthetic. Each case also stores a value of the same kind that
belongs to someone or something else, so matching on the value's shape fails.

**Tools: 12 everyday requests** (`datagen/v21_everyday.go`): six quick web
look-ups, four that need no tool and two that read a pasted page. They replace
surplus connector and encounter cases, and use tools and grading v20 already has.

**Mix gate:** the personal floor rises to 0.45 and the business floor falls to
0.20. Twin coverage falls from 0.40 to 0.28, because the programs v21 removes
supplied many of the paired cases.

Rescheduled plans are deliberately not a family. They are rare in real use.

## Known vector

Seed 123456789, full profile, public surface salt 0:

```
13eeca64d2cfbf533fb1299096b78a1235efde6177171065418e22ad850af3bf
```

## Before v21 can be activated

1. **Reword the everyday cases in the scorer.** The families have 42 fixed
   topics in public source, so a lookup table can learn them. The v20 realizer
   rewords generator slices only. Until it also covers this half, v21 measures
   memorisation as much as memory.
2. **Show that it tracks the product.** Run a set of agents and the product's own
   retrieval, with a feature on and off, on v20 and v21. v21 should move in the
   same direction as product quality more often than v20 does. If it does not,
   change the cases, not the claim.
3. **Check that it still separates agents.** Plain questions may saturate.
4. **Raise the shared ceiling** across the scorer, validator, Platform, screener
   and generator pack policy, using the `ditto-subnet-bench-version-bump` skill.
5. **Give miners the notice** `tandem-upgrades.md` requires.

## Not covered yet

- Messages in other languages, a visible share of real use.
- Follow-ups that depend on the previous message in the same live conversation.
  Each case is still asked on its own.
- Attachments.
- Longer replies are checked for the right fact, not for quality or tone.
