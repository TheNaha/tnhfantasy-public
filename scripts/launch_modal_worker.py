"""Launch TNHFantasy Worker or Interactive Jupyter Notebook on Modal with GPU and comfy-storage.

Usage (the GPU is pinned per entrypoint by its @app.function decorator — there is
no --gpu flag):

    # 1. Interactive Jupyter Lab with Web URL (to open TNHFantasy_Colab_Worker.ipynb):
    modal run scripts/launch_modal_worker.py::jupyter

    # 2. Headless background worker:
    modal run scripts/launch_modal_worker.py::worker --token "$COMFY_PROVIDER_TOKEN"

Default Volume:
    Mounted at /mnt/data with volume name 'comfy-storage' (shared with Modal image worker).
"""

import os
import subprocess
import sys

import modal

APP_NAME = os.getenv("MODAL_APP_NAME", "tnhfantasy-worker")
VOLUME_NAME = os.getenv("MODAL_VOLUME_NAME", "comfy-storage")

app = modal.App(APP_NAME)
vol = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)

# Container image with PyTorch CUDA, git, curl, NetBird, and core worker dependencies
worker_image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "git",
        "curl",
        "wget",
        "tar",
        "procps",
        "build-essential",
        "libgl1",
        "libglib2.0-0",
        "pciutils",
    )
    .pip_install(
        "torch",
        "torchvision",
        "torchaudio",
        "--index-url",
        "https://download.pytorch.org/whl/cu124",
    )
    .pip_install(
        "fastapi",
        "uvicorn",
        "pydantic",
        "httpx",
        "websockets",
        "psutil",
        "pysocks",
        "huggingface_hub",
        "laya",
        "jupyterlab",
        "ipywidgets",
    )
    .run_commands(
        "curl -fsSL https://pkgs.netbird.io/install.sh | sh",
        "mkdir -p /root/tnhfantasy",
    )
)


@app.function(
    image=worker_image,
    volumes={"/mnt/data": vol},
    gpu="A10G",
    timeout=3600 * 8,
    max_containers=1,
)
@modal.web_server(port=8888, startup_timeout=60)
def jupyter():
    """Launch Jupyter Lab web interface to run TNHFantasy_Colab_Worker.ipynb on Modal."""
    # Ensure persistent directories on comfy-storage volume exist
    for sub in [
        "/mnt/data/tnhfantasy",
        "/mnt/data/tnhfantasy/bin",
        "/mnt/data/tnhfantasy/llm_models",
        "/mnt/data/models",
        "/mnt/data/models/checkpoints",
        "/mnt/data/models/loras",
        "/mnt/data/models/vae",
        "/mnt/data/output",
        "/mnt/data/input",
    ]:
        os.makedirs(sub, exist_ok=True)

    # Launch Jupyter Lab without authentication on port 8888 (Modal provides authentication)
    cmd = [
        "jupyter",
        "lab",
        "--ip=0.0.0.0",
        "--port=8888",
        "--no-browser",
        "--allow-root",
        "--NotebookApp.token=''",
        "--NotebookApp.password=''",
        "--ServerApp.disable_check_xsrf=True",
    ]
    subprocess.Popen(cmd, cwd="/root")


@app.function(
    image=worker_image,
    volumes={"/mnt/data": vol},
    gpu="A10G",
    timeout=3600 * 12,
    max_containers=1,
)
def worker(token: str = "", netbird_setup_key: str = "", backend_url: str = ""):
    """Run headless worker directly inside Modal container."""
    print("⚡ Starting TNHFantasy Worker on Modal...")
    repo_dir = "/root/tnhfantasy"
    if not os.path.exists(repo_dir):
        clone_urls = [
            f"https://x-access-token:{token}@github.com/TheNaha/TNHComfy.git" if token else "",
            f"https://x-access-token:{token}@github.com/TheNaha/TNHFantasy.git" if token else "",
            "https://github.com/TheNaha/tnhfantasy-public.git",
            "https://github.com/TheNaha/TNHFantasy.git",
            "https://github.com/TheNaha/TNHComfy.git",
        ]
        cloned = False
        for url in [u for u in clone_urls if u]:
            try:
                subprocess.run(["git", "clone", "--depth", "1", url, repo_dir], check=True)
                cloned = True
                break
            except (subprocess.SubprocessError, OSError):
                pass
        if not cloned:
            raise RuntimeError("Failed to clone TNHFantasy repository on Modal container.")

    sys.path.insert(0, f"{repo_dir}/remote_agent")
    env = dict(
        os.environ,
        DATA_DIR="/mnt/data",
        WORKER_MODE="hybrid",
        PORT="8001",
        HOST="0.0.0.0",
        PERSISTENT_STORAGE_PATH="/mnt/data/tnhfantasy",
        CACHE_IN_RAM="0",  # Low-RAM direct NVMe volume streaming
    )
    if token:
        env["REMOTE_AGENT_TOKEN"] = token
    if netbird_setup_key:
        env["NETBIRD_SETUP_KEY"] = netbird_setup_key
    if backend_url:
        env["BACKEND_URL"] = backend_url

    # `check=True`: the agent exits non-zero on a real misconfiguration (for
    # example a missing REMOTE_AGENT_TOKEN without ALLOW_INSECURE, which raises
    # at startup). Without it this function returned `None` — success — and the
    # deploy looked healthy in Modal while nothing was serving.
    subprocess.run([sys.executable, f"{repo_dir}/remote_agent/server.py"], env=env, check=True)


if __name__ == "__main__":
    print(__doc__)
