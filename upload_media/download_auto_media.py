#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import shutil
import subprocess
import sys
from pathlib import Path


def ensure_gallery_dl() -> str:
    """
    Returns path to gallery-dl executable if available.
    Tries to install with pip if missing.
    """
    exe = shutil.which("gallery-dl")
    if exe:
        return exe

    print("[!] gallery-dl bulunamadı. pip ile kuruluyor...", file=sys.stderr)
    try:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "-U", "gallery-dl"])
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"[x] gallery-dl kurulamadı: {e}")

    exe = shutil.which("gallery-dl")
    if not exe:
        raise SystemExit("[x] gallery-dl hala PATH üzerinde değil. Yeni terminal açıp tekrar dene.")
    return exe


def run_gallery_dl(exe: str, url: str, outdir: Path, rate: str | None, retries: int, verbose: bool) -> int:
    outdir.mkdir(parents=True, exist_ok=True)

    cmd = [
        exe,
        "--directory", str(outdir),
        "--retries", str(retries),
    ]

    # Basit hız limiti (ör: "2M", "500K") — gallery-dl destekler
    if rate:
        cmd += ["--limit-rate", rate]

    if verbose:
        cmd += ["-v"]

    cmd.append(url)

    print(f"\n[>] Çalıştırılıyor: {' '.join(cmd)}")
    try:
        return subprocess.call(cmd)
    except FileNotFoundError:
        return 127


def main():
    parser = argparse.ArgumentParser(
        description="gallery-dl ile Unsplash (ve diğer desteklenen siteler) görsellerini Python üzerinden indir."
    )
    parser.add_argument(
        "urls",
        nargs="*",
        default=["https://unsplash.com/s/photos/programming"],
        help="İndirilecek URL(ler). Örn: https://unsplash.com/s/photos/nft",
    )
    parser.add_argument(
        "-o", "--out",
        default="downloads",
        help="Çıktı klasörü (varsayılan: downloads)",
    )
    parser.add_argument(
        "--rate",
        default=None,
        help="Hız limiti. Örn: 2M, 500K (opsiyonel)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=5,
        help="Hata olursa tekrar deneme sayısı (varsayılan: 5)",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Detaylı log",
    )

    args = parser.parse_args()
    exe = ensure_gallery_dl()

    script_dir = Path(__file__).resolve().parent
    outdir = Path(args.out)
    if not outdir.is_absolute():
        outdir = script_dir / outdir
    outdir = outdir.resolve()
    print(f"[i] Çıktı klasörü: {outdir}")

    exit_code = 0
    for url in args.urls:
        code = run_gallery_dl(exe, url, outdir, args.rate, args.retries, args.verbose)
        if code != 0:
            print(f"[!] Hata kodu {code}: {url}", file=sys.stderr)
            exit_code = code

    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
