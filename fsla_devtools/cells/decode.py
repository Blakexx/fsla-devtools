"""DECODE CELLS: one decode step's input as data -- the token's routing on every level-side of its write head and of the
``group`` read heads that read its state, drawn at a stated density, the values it writes, and the state it steps from.

A decode cell (`fsla_devtools.cells.form.Cell`, kind `decode`) is ``B`` sequences of ``H`` write heads, each read by
``group`` read heads (``G``), over a routing of ``D`` levels at the value width ``dv``, taking ONE step (``tokens`` is
1). Its ROUTING states each level-side's live digits as a count -- `dense` (every digit) or `k<n>` (exactly n nonzero
digits) -- one write entry a level and one read tuple every read head reads by, each read head its own draw. Its STATE
is what the step steps from: `fresh` (the empty state) or `carried` (a drawn state, every leaf populated). It holds the
input and never how a kernel runs it: a grid, a ring depth or an arm are the kernel's, so two kernels timed on one cell
read the same tensors.

Symbols, each at first use: ``D`` = routing depth, ``w_l`` = level ``l``'s digit count, ``N = prod_l w_l`` = the
state's leaves, ``G`` = the read heads a write head (`group`), ``dv`` = the value width.

`realize` draws it: ``[B, 1, H G, w_l]`` read and ``[B, 1, H, w_l]`` write amplitudes a level (a row-normalized simplex
draw of the entry's live digits, `fsla_devtools.cells.carry.simplex`), ``[B, 1, H, dv]`` values, in bf16, and a
carried cell's entry state, ``[B H, N, dv + 1]`` fp32 in CANONICAL leaf order (level 0 the most significant digit; the
value channels ``0.1 * N(0, 1)``, the mass column their magnitudes), drawn after every operand.

Standard library until a draw is realized: `realize` imports torch where it is called.
"""
from __future__ import annotations

from dataclasses import dataclass

#: the states a decode step steps from
STATES = ("fresh", "carried")


def check(cell) -> None:
    """A decode cell's own rules (`form.cell` calls it): one step, one write entry a level and one read tuple every read
    head reads by (each head its own draw), no entry drawing more digits than its level holds, and a state it steps
    from."""
    from .form import entry

    r = cell.routing
    if r is None or not r.topology or len(r.write) != r.D or len(r.read) != 1 or len(r.read[0]) != r.D:
        raise ValueError(f"a decode cell states one write entry a level and one read tuple every read head reads by, "
                         f"of one entry a level; got {r}")
    if cell.tokens != 1:
        raise ValueError(f"a decode cell is one step: its tokens are 1, got {cell.tokens}")
    if cell.state not in STATES:
        raise ValueError(f"a decode step steps from one of {STATES}; got {cell.state!r}")
    for word, width in (*zip(r.write, r.topology, strict=True), *zip(r.read[0], r.topology, strict=True)):
        k = entry(word)[1]
        if k is not None and k > width:
            raise ValueError(f"the entry {word!r} draws more digits than its level's {width}")


@dataclass(frozen=True, slots=True)
class RealizedDecode:
    """A drawn decode cell: the bf16 operands a step gets, and a carried cell's entry state."""

    #: the drawn cell (`form.Cell`, kind decode)
    cell: object
    #: per level ``[B, 1, H G, w_l]``, each write head's ``G`` read heads consecutive
    read: tuple
    #: per level ``[B, 1, H, w_l]``
    write: tuple
    #: ``[B, 1, H, dv]``
    v: object
    #: ``[B H, N, dv + 1]`` fp32, canonical leaf order, or None for a fresh cell
    entry: object = None


def realize(cell, device: str = "cuda") -> RealizedDecode:
    """Draw ``cell``: each read level at its ``H G`` read heads, then each write level, in level order -- `dense` a dense
    simplex row, `k<n>` exactly n nonzero digits -- then the values, then a carried cell's entry state."""
    import torch

    from .carry import simplex
    from .form import entry

    gen = torch.Generator(device=device).manual_seed(cell.seed)
    B, H, G = cell.B, cell.H, cell.group
    widths = cell.routing.topology

    def draw(width, word, heads):
        return simplex((B, 1, heads, width), entry(word)[1], gen, device).to(torch.bfloat16)

    (reads,) = cell.routing.read
    read = tuple(draw(w, reads[level], H * G) for level, w in enumerate(widths))
    write = tuple(draw(w, cell.routing.write[level], H) for level, w in enumerate(widths))
    v = torch.randn(B, 1, H, cell.dv, device=device, dtype=torch.float64, generator=gen).to(torch.bfloat16)
    state = None
    if cell.state == "carried":
        state = 0.1 * torch.randn(B * H, cell.routing.N, cell.dv + 1, device=device, dtype=torch.float64, generator=gen)
        state[..., cell.dv] = state[..., cell.dv].abs()
        state = state.to(torch.float32)
    return RealizedDecode(cell=cell, read=read, write=write, v=v, entry=state)


__all__ = ["STATES", "RealizedDecode", "check", "realize"]
