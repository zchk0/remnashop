"""Read-only comparison with GHCR v0.10.42-zchk0, run from the old Compose directory."""

import subprocess
import sys

# OCI index sha256:5d75318ec56cfdf2a528e4ebac9d04063daca6a318ef7f987cba24cd7143a881
IMAGES = {
    "amd64": "sha256:fee967633d1f287b980ac25660a0d7a4801438979b551bf49894e5091e2c21bd",
    "arm64": "sha256:36cf6431f63dd7e2bf86c7ea84139add3f1611c752f20edffda33fd3da4c9497",
}
APPS = ("remnashop", "remnashop-taskiq-worker", "remnashop-taskiq-scheduler")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check():
    expected = None
    for service in (*APPS, "remnashop-db", "remnashop-redis"):
        ids = docker("compose", "ps", "-q", service).splitlines()
        if len(ids) != 1:
            sys.exit(f"{service}: expected exactly one running container")
        status, image = docker(
            "inspect", "--format", "{{.State.Status}} {{.Image}}", ids[0]
        ).split()
        print(service, status, image)
        if status != "running":
            sys.exit(f"{service}: not running")
        if service in APPS:
            arch = docker("image", "inspect", "--format", "{{.Architecture}}", image)
            if expected is None:
                expected = IMAGES.get(arch)
            if image != expected or image != IMAGES.get(arch):
                sys.exit(f"{service}: unexpected image for v0.10.42-zchk0 on {arch}")
    print("All three application images match v0.10.42-zchk0.")


if __name__ == "__main__":
    check()
