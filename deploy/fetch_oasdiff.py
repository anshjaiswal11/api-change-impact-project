import hashlib
import io
import shutil
import tarfile
from pathlib import Path
from urllib.request import urlopen


RELEASE = "https://github.com/oasdiff/oasdiff/releases/download/v1.45.0/oasdiff_1.45.0_linux_amd64.tar.gz"
SHA256 = "faf630348c2618d855cefa27ecb3b35dd72e3cc4b8d938b9bc3a6cc2689c7d38"


def main() -> None:
    with urlopen(RELEASE, timeout=45) as response:
        archive = response.read(20 * 1024 * 1024)
    if hashlib.sha256(archive).hexdigest() != SHA256:
        raise RuntimeError("The oasdiff release archive did not match its pinned checksum.")

    destination = Path(__file__).resolve().parents[1] / "bin" / "oasdiff"
    destination.parent.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.getmember("oasdiff")
        if not member.isfile():
            raise RuntimeError("The oasdiff release did not contain a regular executable file.")
        with tar.extractfile(member) as source, destination.open("wb") as output:
            shutil.copyfileobj(source, output)
    destination.chmod(0o755)


if __name__ == "__main__":
    main()
