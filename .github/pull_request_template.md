**What this changes**

**How it was checked**

- [ ] Both test suites pass (`user-sim`; `runner` with `PALE_REQUIRE_RUNTIME=1`), and a fix comes with a test that fails without it
- [ ] `user-sim/pale-user check` / `selftest` and `runner/pale-run validate` pass for the sample tasks
- [ ] `python3 tools/check_refs.py` finds nothing
- [ ] Runs with real models, if the change is about them: which models, how many runs, what came out

**Documents changed with it** (a change to what the code reads or does changes the document that describes it)

**Not checked**, and why
