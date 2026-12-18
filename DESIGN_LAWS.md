# Design laws

The rules every project is designed against. Each law has a one-line meaning
and what it asks of any project — a web page, a CLI, an API, a bot or a
device. When you change something people see or use, check the change
against this list.

This file is identical in every personal repo. Don't edit it here: change it
in the Obsidian vault (`Second Brain/_Templates/Repo Kit/templates/`) and run
`repo-kit sync`. Project-specific notes on how a law applies belong in that
project's `DESIGN.md`.

---

## How people perceive it

### Aesthetic-usability effect
People treat something that looks good as easier to use, and forgive small
problems in it.
- **In practice:** no unfinished placeholders in anything shipped. Pick one
  visual (or output) style and keep it consistent.

### Law of Prägnanz
People read complex shapes in the simplest form they can.
- **In practice:** each element has one job and a plain shape. Cut
  decoration that doesn't carry meaning.

### Law of proximity
Things placed close together read as a group.
- **In practice:** keep related things tight and unrelated things apart —
  in layouts, in CLI output, in config files, in code.

### Law of common region
Things inside a shared boundary read as a group.
- **In practice:** group related items inside one container (a card, a
  section, a block of output) and give each group one clear header.

### Law of similarity
Things that look alike are read as doing the same job.
- **In practice:** same function, same look; different function, different
  look. Status markers, links, buttons, messages and log levels stay
  consistent everywhere.

### Uniform connectedness
Things that are visually connected, by a line or a shared color, read as
more related than things that are only close together.
- **In practice:** when two views show the same thing, link them both ways,
  and use color or lines only where the connection is real.

### Von Restorff effect
The one thing that looks different is the one people remember.
- **In practice:** give the primary action the only distinctive style, and
  reserve the accent color (or emphasis) for one meaning.

---

## How people move through it

### Serial position effect
People remember the first and last items in a list best.
- **In practice:** put the strongest item first and the most memorable one
  last.

### Peak-end rule
People judge an experience by its best moment and its end.
- **In practice:** design the high point on purpose, and end on something
  useful (a next step, a clear result, a way to reach you), not a dead end.

### Goal-gradient effect
People speed up as they get closer to a goal, and visible progress helps.
- **In practice:** show progress for anything multi-step or slow — steps
  done, the current step, what's left.

### Zeigarnik effect
People remember unfinished things better than finished ones.
- **In practice:** show in-progress work honestly ("tested, not deployed")
  rather than hiding it or overclaiming.

### Progressive disclosure
Show the essentials first and reveal detail on request.
- **In practice:** summary → detail → full write-up, each layer shorter than
  the next. Sensible defaults first, advanced options behind a flag or link.

### Recognition over recall
Make options visible so people don't have to remember them.
- **In practice:** show where the user is and what they can do next: nav
  that marks the current place, `--help` that lists commands, errors that
  name the fix.

### Paradox of the active user
People skip instructions and start clicking.
- **In practice:** it should work without reading anything first. Hints are
  one short line, not a manual.

---

## How much it asks of people

### Cognitive load
Every extra thing on screen costs attention.
- **In practice:** one idea per element, short labels, no repeated text.

### Pareto principle
About 80% of the value comes from 20% of the content.
- **In practice:** put the strongest evidence and most-used features where
  someone who only skims still gets them.

### Occam's razor
Of two designs that do the job, pick the simpler one.
- **In practice:** fewest dependencies, fewest moving parts. Every new
  element has to replace something or earn its place.

### Tesler's law
Some complexity can't be removed. The question is whether the system carries
it or the user does.
- **In practice:** the system carries it — one-click actions, automatic
  setup, sensible defaults, no manual steps the code could do.

### Parkinson's law
Work expands to fill the time it's given. Attention does too.
- **In practice:** give every element a size budget (words, steps, seconds)
  and keep to it.

### Default effect
Most people keep the default.
- **In practice:** make the default the right choice for most people:
  follow system settings, open the most useful thing first, and make the
  primary action the one that needs no setup.
