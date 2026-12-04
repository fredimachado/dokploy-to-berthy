"""Smoke test of the read-only Docker calls dokploy-export makes, against the
local Docker daemon. It only lists and inspects; it never creates anything.
`docker compose config` reads a temporary Compose file and does not contact
the daemon.

Run: python3 tests/smoke_real_docker.py
"""

import importlib.machinery
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("dokploy_export", os.path.join(os.path.dirname(HERE), "dokploy-export"))
spec = importlib.util.spec_from_loader("dokploy_export", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)

d = m.RealDocker()
try:
    info = d.info()
except m.DockerError as e:
    info = None
    print("daemon calls skipped:", e)
if info is not None:
    print("server", info.get("ServerVersion"), "swarm", (info.get("Swarm") or {}).get("LocalNodeState"))
    svcs = d.services()
    print("services", len(svcs), [s["Spec"]["Name"] for s in svcs][:5])
    ctrs = d.containers()
    print("containers", len(ctrs))
    nets = d.networks()
    print("networks", len(nets), sorted(n["Name"] for n in nets)[:6])
    print("volumes (missing name)", d.volumes(["does-not-exist-volume"]))
    print("images", len(d.images([c.get("Image") for c in ctrs[:3]])))
with tempfile.TemporaryDirectory() as tmp:
    f = os.path.join(tmp, "docker-compose.yml")
    env = os.path.join(tmp, ".env")
    with open(f, "w") as fh:
        fh.write("services:\n  web:\n    image: nginx:1.27\n    environment:\n      - A=${A}\n      - B=literal-value\n"
                 "    volumes:\n      - data:/data\nvolumes:\n  data: {}\n")
    with open(env, "w") as fh:
        fh.write('A="from \\"env\\" file"\nCOMPOSE_PROJECT_NAME="smoke"\n')
    cfg = m.normalize_compose_config(d.compose_config("smoke-d2b", tmp, [f], [env]))
    print("compose config env", cfg["services"]["web"]["environment"], "volumes", cfg.get("volumes"))
    assert cfg["services"]["web"]["environment"]["A"] == "${A}", cfg["services"]["web"]["environment"]
    hashes = d.compose_hashes("smoke-d2b", tmp, [f], [env])
    print("compose hashes", hashes)
    assert set(hashes) == {"web"}
print("du of tmp", d.du_kib(tempfile.gettempdir()) is not None)
print("ok")
