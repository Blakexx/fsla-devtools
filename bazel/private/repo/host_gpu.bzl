"""THE `host_gpu` TAG'S REPOSITORY: the machine's devices' identity, an input of every instrument and diff side on the
device, written from the dev config's `machine.devices` (fsla_devtools.graph.devices) -- never detected: no tool runs here.
A device test is keyed on its execution platform instead (`local`'s `gpu_devices`, docs/specs/router/gpu-routing.md#gpu-routing).
"""

def _host_gpu_impl(rctx):
    #: the devices the front door hands every repository rule (`--repo_env=FSLA_HOST_DEVICES`, from `machine.devices`); read
    #: through the repository environment, so a changed config re-fetches this repository and nothing else
    encoded = rctx.getenv("FSLA_HOST_DEVICES")
    if encoded == None:
        fail("FSLA_HOST_DEVICES is unset: run Bazel through its front door, `bazel` (fsla_devtools.graph.front_door)")
    devices = json.decode(encoded)
    if not devices:
        #: only a target on the device reads this repository, and one on a machine that names no device refuses
        fail("machine.devices names no device: a target on the device is keyed on the machine's devices -- set them in the " +
             "dev config's machine.json (`bazel run //:check` prints the line from nvidia-smi), or run one that needs none")
    lines = ["%d, %s, %s, %s, %s, %d MiB\n" % (i, d["name"], d["uuid"], d["driver"], d["compute_cap"], d["memory_mib"])
             for i, d in enumerate(devices)]
    rctx.file("identity.txt", "# THE MACHINE'S DEVICES, an input of every target on the device\n" + "".join(lines))
    rctx.file("BUILD.bazel", 'exports_files(["identity.txt"], visibility = ["//visibility:public"])\n')

host_gpu_repo = repository_rule(
    implementation = _host_gpu_impl,
    doc = "The machine's devices (each one's name, UUID, driver and compute capability) from the dev config, an input " +
          "of every instrument on the device: a result is the device's, never replayed for another.",
)
