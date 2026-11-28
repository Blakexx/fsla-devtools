"""THE `host_gpu` TAG'S REPOSITORY: the machine's devices' identity, an input of every device test tier.
"""

def _host_gpu_impl(rctx):
    #: only a device tier reads this repository, and a device tier on a machine that cannot name its devices refuses
    smi = rctx.which("nvidia-smi")
    if not smi:
        fail("no nvidia-smi on PATH: a device test tier is keyed on the machine's devices -- load the NVIDIA driver, " +
             "whose nvidia-smi names them, or run a tier that needs none")
    #: read again when the driver moves: its tools move with it
    rctx.watch(smi)
    found = rctx.execute([smi, "--query-gpu=index,name,uuid,driver_version,compute_cap,memory.total", "--format=csv,noheader"])
    if found.return_code != 0 or not found.stdout.strip():
        fail("nvidia-smi names no device (exit %d): %s -- a device test tier needs one" % (found.return_code, found.stderr))
    rctx.file("identity.txt", "# THE MACHINE'S DEVICES, an input of every device test tier\n" + found.stdout)
    rctx.file("BUILD.bazel", 'exports_files(["identity.txt"], visibility = ["//visibility:public"])\n')

host_gpu_repo = repository_rule(
    implementation = _host_gpu_impl,
    #: read at every fetch, so a device swapped under one driver is the key's too
    local = True,
    doc = "The machine's devices (each one's name, UUID, driver and compute capability), an input of every device " +
          "test tier: a pass is the device's, never replayed for another.",
)
