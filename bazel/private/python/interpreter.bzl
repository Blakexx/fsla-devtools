"""THE INTERPRETER AN ACTION RUNS: an environment repository's `:python` (the environment extension's `python` tag), the
binary of rules_python's hermetic CPython at the environment's version -- the one file a rule's `_python` attribute
takes and runs -- carrying every file of that interpreter, its standard library among them, which it finds beside itself
and reads at its start; and `python_inputs`, the inputs of an action that runs it, so the interpreter's files are
declared inputs wherever the action runs (a sandbox, a remote executor), never only a machine path it resolves."""

PythonStdlibInfo = provider(
    doc = "The files an interpreter reads beside its binary: its standard library, its headers, its own bin/.",
    fields = {"files": "the interpreter's files, a depset"},
)

def _interpreter_impl(ctx):
    return [DefaultInfo(files = depset([ctx.file.binary])), PythonStdlibInfo(files = depset(ctx.files.stdlib))]

interpreter = rule(
    implementation = _interpreter_impl,
    attrs = {
        "binary": attr.label(mandatory = True, allow_single_file = True, doc = "the interpreter's binary"),
        "stdlib": attr.label(mandatory = True, doc = "its files (the rules_python runtime repository's `:files`)"),
    },
    doc = "The interpreter: its binary, the target's one file, and its files (`PythonStdlibInfo`).",
)

def python_inputs(python, inputs = [], transitive = []):
    """The inputs of an action that runs `python` (an `interpreter`, as a rule's attribute holds it): `inputs` and the
    depsets `transitive`, and the interpreter's files."""
    return depset(inputs, transitive = transitive + [python[PythonStdlibInfo].files])
