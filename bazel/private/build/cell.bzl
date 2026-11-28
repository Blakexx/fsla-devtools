"""A CELL'S DESCRIPTION as a build output (`cell`, which the environment extension's `cells` tag declares one of a central
cell): its record and the digest of the code that draws it, never its tensors.
"""

CellInfo = provider(
    doc = "A cell's description: its record (provider, parameters, seed) and the digest of the code that draws it.",
    fields = {"name": "the cell's name", "description": "the description's JSON file"},
)

def _cell_impl(ctx):
    return [DefaultInfo(files = depset([ctx.file.src])), CellInfo(name = ctx.label.name, description = ctx.file.src)]

cell = rule(
    implementation = _cell_impl,
    attrs = {"src": attr.label(mandatory = True, allow_single_file = [".json"], doc = "the cell's description")},
    doc = "A cell as a build output: its description, a few hundred bytes, never its tensors.",
)
