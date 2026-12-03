# Tests and the gate

```bash
bazel test --config=gate //...
```

The gate is ruff, its blank-line family, the tests, the declaration check, the Bazel release check, the doc
references and the rules' check, on the graph's own environment. `bazel test //...` also builds the measurement rules' own targets
(`tests/rules/`: a bundle of the stub sides and entries, two diff sides, a session, one at two processes a bundle and
a memory pass) and
runs the verdict between the sides and its gate (`//tests/rules:planted_test`), which must see the planted difference.
The whole graph is the gate, run by CI on each push to master -- `bazel test --config=gate //...` (the config is
`bazel/gate.bazelrc`, which the front door reads for every repository: the whole graph less every target that needs a
device, keeping no analysis state after it; CI's gate and nightly build run the same config); the commit hook (`.githooks/pre-commit`) runs only the content tripwire over the staged diff.
