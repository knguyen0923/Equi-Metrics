# Equi-Metrics — Instructions for Claude

<!-- How Claude should work in this repo: commands, conventions, boundaries. -->

## Start of a session

1. Read `STATUS.md`. If its "In flight" section is not "Nothing in progress,"
   pick up from there before doing anything else.
2. Check every design change against `DESIGN_LAWS.md`.

## Pausing mid-task

When context is running low (about 90% used) or the user says pause, stop at
the next safe point and update `STATUS.md` → "In flight": what's done, what's
half-finished (with file paths), and the exact next step — specific enough
that a fresh session with no memory of this one can continue. Then update its
"Last updated" line and `STATUS_COMMIT` marker.

## Commands

<!-- build / test / run commands, one line each -->

## Conventions

<!-- language, style, branch and commit rules for this repo -->

## Repo kit

This repo uses the standard doc set from the repo kit. Each file answers one
question — put things in the file that owns them:

| File | Question |
|---|---|
| `README.md` | What is this and how do I run it? |
| `DESIGN.md` | How is this project built? |
| `DESIGN_LAWS.md` | What rules does every project follow? (shared — don't edit here) |
| `ROADMAP.md` | What are we going to build? |
| `STATUS.md` | Where are we right now? (incl. "In flight" when paused mid-task) |
| `TAKEAWAYS.md` | What did we learn? |
| `RESUME.md` | How do I describe this on a resume? (bullets only) |

`DESIGN_LAWS.md` is the same file in every personal repo; change it in the
Obsidian vault (`Second Brain/_Templates/Repo Kit/templates/`) and run
`repo-kit sync`.
