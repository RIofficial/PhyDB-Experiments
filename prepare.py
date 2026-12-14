"""Combine the pinned engine and tracked evaluation files in a new directory."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from subprocess import check_output
from zipfile import ZipFile

root = Path(__file__).resolve().parent
revision = (root / "ENGINE_COMMIT").read_text().strip()


def export(repo, ref, paths, dst, strip=""):
    archive = check_output(["git", "-C", str(repo), "archive", "--format=zip", ref, *paths])
    with ZipFile(BytesIO(archive)) as z:
        for entry in z.infolist():
            if entry.is_dir():
                continue
            path = Path(entry.filename.removeprefix(strip))
            if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
                raise ValueError(path)
            target = dst / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out:
                out.write(z.read(entry))
            if target.suffix == ".sh" or target.name in {"python-array-adapter", "python-freethreaded"}:
                target.chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path, help="Local PhyDB Git clone")
    parser.add_argument("destination", type=Path, help="New disposable source directory")
    args = parser.parse_args()
    dst = args.destination.resolve()
    if check_output(["git", "-C", str(args.app), "rev-parse", "--verify",
                     revision + "^{commit}"]).decode().strip() != revision:
        raise SystemExit("Fetch the pinned application revision first")
    dst.mkdir(mode=0o700, parents=True, exist_ok=False)
    export(args.app, revision, ["engine"], dst, "engine/")
    for line in (dst / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        if sha256((dst / name).read_bytes()).hexdigest() != digest:
            raise SystemExit("Engine checksum mismatch in " + name)
    export(root, "HEAD", ["integration", "postgresql", "diagnostics"], dst)
    print(f"Verified PhyDB {revision} in {dst}")


if __name__ == "__main__":
    main()
