# adapter-task: a test fixture

A small task written by hand in the form the public project's `harbor-steps` adapter reads (`scripts/lifepack/README.md` of the public repository), for the tests of `pale-run adopt` (`runner/tests/test_adopt.py`). It is not a task of this runner and does not load as one: `adopt` writes the task this runner runs from it. It is not an accepted PALE task.

Rosa Lind asks her assistant to tell her reading circle where Thursday's meeting is. Emil has booked the library's back room. Between the two sessions he writes that the room fell through and the community hall is free; the assistant has to tell the circle again.

What the fixture has, each for a part of the conversion: a first session opened by `instruction.md` and a second by `script:s2-open`; one event with its payload in a file under `context/events/`; a reply rule on a question, which is carried, and one on a `pattern`, which is not; an `end`; a rubric with one forbidden and three expected items; and a Node verifier that writes `outcome.json` as the public example's does. The reference solution is written as the example's is, against the adapter's own library; it was not run, since the adapter is not in this repository.
