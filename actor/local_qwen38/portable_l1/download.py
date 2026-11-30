"""Download the pinned BF16 model or Level-1 data; no private assets are bundled."""
import argparse
import json
import os
from pathlib import Path
import tarfile
import tempfile

MODEL_ID = "Qwen/Qwen3.8-27B"
MODEL_REVISION = "37561816e66b5b9153b1b64c10968c18c1e6f4a0"
DATASET_ID = "zai-org/Vision2Web"
DATASET_REVISION = "8f03299d92b9bd852e93852d0c21e8a4848ab661"
WEIGHT_BYTES = 55563006776


def validate_dataset(root):
    webpage = Path(root) / "webpage"
    tasks = sorted(p for p in webpage.iterdir() if p.is_dir() and not p.name.startswith("."))
    if len(tasks) != 100:
        raise ValueError(f"Expected 100 Level-1 tasks, found {len(tasks)}")
    for task in tasks:
        workflow = json.loads((task / "workflow.json").read_text())
        if not isinstance(workflow, list):
            raise ValueError(f"Invalid workflow: {task.name}")
        for name in ("desktop", "tablet", "mobile"):
            if not (task / "prototypes" / f"{name}.jpg").is_file():
                raise ValueError(f"Missing {name} prototype in {task.name}")
    return [p.name for p in tasks]


def safe_extract(archive, destination):
    """Reject links, devices and paths outside the expected webpage tree."""
    root = Path(destination).resolve()
    with tarfile.open(archive) as source:
        for member in source.getmembers():
            path = Path(member.name)
            resolved = (root / path).resolve()
            if (path.is_absolute() or ".." in path.parts
                    or not resolved.is_relative_to(root)
                    or not path.parts or path.parts[0] != "webpage"
                    or not (member.isfile() or member.isdir())):
                raise ValueError(f"Unsafe archive member: {member.name}")
        if not hasattr(tarfile, "data_filter"):
            raise RuntimeError("Use a maintained Python 3.11+ with tarfile data_filter")
        source.extractall(root, filter="data")


def download_data(destination):
    from huggingface_hub import hf_hub_download
    destination = Path(destination).expanduser().resolve()
    destination.mkdir(parents=True, exist_ok=True)
    stamp = destination / ".vision2web-l1-source.json"
    if (destination / "webpage").exists():
        if not stamp.is_file() or json.loads(stamp.read_text()).get("revision") != DATASET_REVISION:
            raise ValueError("Existing webpage data has no matching provenance marker; use a fresh V2W_DATASETS_DIR. Existing files were not changed.")
        names = validate_dataset(destination)
        print(f"Pinned Level-1 data already present: {len(names)} tasks")
        return
    archive = Path(hf_hub_download(DATASET_ID, "archives/webpage.tar.gz", repo_type="dataset", revision=DATASET_REVISION))
    with tempfile.TemporaryDirectory(prefix=".v2w-extract-", dir=destination) as staging:
        safe_extract(archive, staging)
        names = validate_dataset(staging)
        (Path(staging) / "webpage").rename(destination / "webpage")
    stamp.write_text(json.dumps({"dataset": DATASET_ID, "revision": DATASET_REVISION,
                                "tasks": names}, indent=2) + "\n")
    print(f"Downloaded and validated {len(names)} Level-1 tasks at {destination}")


def download_model(destination):
    from huggingface_hub import snapshot_download
    destination = Path(destination).expanduser().resolve()
    snapshot_download(MODEL_ID, revision=MODEL_REVISION, local_dir=destination, max_workers=8)
    index = json.loads((destination / "model.safetensors.index.json").read_text())
    shards = sorted(set(index["weight_map"].values()))
    if any(Path(name).name != name for name in shards):
        raise ValueError("Unexpected model shard path")
    size = sum((destination / name).stat().st_size for name in shards)
    if len(shards) != 18 or size != WEIGHT_BYTES:
        raise ValueError(f"Pinned BF16 model mismatch: {len(shards)} shards / {size} bytes")
    (destination / ".vision2web-model-source.json").write_text(json.dumps({
        "model": MODEL_ID, "revision": MODEL_REVISION, "weight_shards": len(shards),
        "weight_bytes": size, "dtype": "bfloat16"}, indent=2) + "\n")
    print(f"Downloaded pinned BF16 model at {destination}: {len(shards)} shards")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("data", "model"))
    parser.add_argument("--destination", type=Path)
    args = parser.parse_args()
    name = "V2W_DATASETS_DIR" if args.stage == "data" else "V2W_MODEL_DIR"
    destination = args.destination or os.environ.get(name)
    if not destination:
        parser.error(f"Set {name} or --destination")
    (download_data if args.stage == "data" else download_model)(destination)
