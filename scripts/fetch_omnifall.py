"""Reproducible, revision-pinned OmniFall dataset downloader (local evaluation only).

Fetches OmniFall annotations, split CSVs, metadata, and optional video splits from
Hugging Face (`simplexsigil2/omnifall`) pinned to an exact commit SHA, plus supported
open-access video archives (GMDCSA24 MIT staged subset, OF-Syn AV1 tar stream, and
OOPS-Fall / OF-ItW wild holdout stream).

License & Privacy Compliance:
- OmniFall annotations, split definitions, and OF-Syn videos are licensed under
  CC BY-NC-SA 4.0 (evaluation and internal research/testing only; never redistributed
  or used to train commercial production weights).
- Raw videos are stored exclusively under gitignored `eval/datasets/omnifall/` and
  must NEVER be committed to git or shipped in container images/artifacts.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import re
import shutil
import tarfile
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from huggingface_hub import hf_hub_download, hf_hub_url

OMNIFALL_HF_REPO = "simplexsigil2/omnifall"
OMNIFALL_HF_REVISION = "83572a37b9e3081df8c06a56874b1d1f2a19386c"

# Open-access mirror for OOPS archive (used strictly as local wild holdout; CC BY-NC-SA 4.0)
OOPS_HF_MIRROR_REPO = "pengxiang/oops"
OOPS_HF_MIRROR_REVISION = "8ca3e64b264576404b1f80c94f11027a72f24f0e"
OOPS_UPSTREAM_URL = "https://oops.cs.columbia.edu/data/video_and_anns.tar.gz"

# Open-access MIT-licensed staged fall dataset (160 videos, ~1.1 GB)
GMDCSA24_ARCHIVE_URL = (
    "https://codeload.github.com/ekramalam/"
    "GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos/"
    "tar.gz/refs/heads/master"
)

OMNIFALL_LABEL_FILES: tuple[str, ...] = (
    "labels/label2id.csv",
    "labels/GMDCSA24.csv",
    "labels/OOPS.csv",
    "labels/caucafall.csv",
    "labels/cmdfall.csv",
    "labels/edf.csv",
    "labels/le2i.csv",
    "labels/mcfd.csv",
    "labels/occu.csv",
    "labels/of-syn.csv",
    "labels/up_fall.csv",
)

OMNIFALL_METADATA_FILES: tuple[str, ...] = (
    "videos/metadata.csv",
    "data_files/oops_video_mapping.csv",
)

OMNIFALL_SPLIT_FILES: tuple[str, ...] = (
    "splits/cs/gmdcsa24/train.csv",
    "splits/cs/gmdcsa24/val.csv",
    "splits/cs/gmdcsa24/test.csv",
    "splits/cv/gmdcsa24/train.csv",
    "splits/cv/gmdcsa24/val.csv",
    "splits/cv/gmdcsa24/test.csv",
    "splits/cs/caucafall/train.csv",
    "splits/cs/caucafall/val.csv",
    "splits/cs/caucafall/test.csv",
    "splits/cv/caucafall/train.csv",
    "splits/cs/le2i/train.csv",
    "splits/cs/le2i/val.csv",
    "splits/cs/le2i/test.csv",
    "splits/cv/le2i/train.csv",
    "splits/cv/le2i/val.csv",
    "splits/cv/le2i/test.csv",
    "splits/cs/mcfd/train.csv",
    "splits/cv/mcfd/train.csv",
    "splits/cv/mcfd/val.csv",
    "splits/cv/mcfd/test.csv",
    "splits/cs/edf/train.csv",
    "splits/cs/edf/val.csv",
    "splits/cs/edf/test.csv",
    "splits/cv/edf/train.csv",
    "splits/cv/edf/val.csv",
    "splits/cv/edf/test.csv",
    "splits/cs/occu/train.csv",
    "splits/cs/occu/val.csv",
    "splits/cs/occu/test.csv",
    "splits/cv/occu/train.csv",
    "splits/cv/occu/val.csv",
    "splits/cv/occu/test.csv",
    "splits/cs/OOPS/train.csv",
    "splits/cs/OOPS/val.csv",
    "splits/cs/OOPS/test.csv",
    "splits/syn/random/train.csv",
    "splits/syn/random/val.csv",
    "splits/syn/random/test.csv",
    "splits/syn/cross_age/train.csv",
    "splits/syn/cross_age/val.csv",
    "splits/syn/cross_age/test.csv",
)


@dataclass(frozen=True)
class DatasetLicenseEntry:
    dataset: str
    domain: str
    license: str
    evaluation_allowed: bool
    redistribution_allowed: bool
    commercial_training_allowed: bool
    source_url: str
    notes: str


OMNIFALL_LICENSE_LEDGER: tuple[DatasetLicenseEntry, ...] = (
    DatasetLicenseEntry(
        dataset="omnifall-annotations",
        domain="annotations",
        license="CC BY-NC-SA 4.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://huggingface.co/datasets/simplexsigil2/omnifall",
        notes="16-class temporal annotations and split CSVs; local/internal evaluation only.",
    ),
    DatasetLicenseEntry(
        dataset="of-syn",
        domain="synthetic",
        license="CC BY-NC-SA 4.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://huggingface.co/datasets/simplexsigil2/omnifall",
        notes="12,000 structured-prompt AV1 synthetic videos with demographic & camera metadata.",
    ),
    DatasetLicenseEntry(
        dataset="GMDCSA24",
        domain="staged",
        license="MIT (repository license)",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://github.com/ekramalam/GMDCSA24-A-Dataset-for-Human-Fall-Detection-in-Videos",
        notes="160 staged RGB videos (4 subjects, Fall & ADL). Do not redistribute human video clips.",
    ),
    DatasetLicenseEntry(
        dataset="caucafall",
        domain="staged",
        license="CC BY 4.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://data.mendeley.com/datasets/7w7fccy7ky/4",
        notes="100 staged videos (10 subjects) with fall-direction folders (forward/backwards/side).",
    ),
    DatasetLicenseEntry(
        dataset="edf",
        domain="staged",
        license="CC BY 4.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://doi.org/10.5281/zenodo.15494102",
        notes="10 multi-view (2 views) staged videos on Zenodo.",
    ),
    DatasetLicenseEntry(
        dataset="occu",
        domain="staged",
        license="CC BY 4.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://doi.org/10.5281/zenodo.15494102",
        notes="10 multi-view (2 views) occluded fall videos on Zenodo.",
    ),
    DatasetLicenseEntry(
        dataset="le2i",
        domain="staged",
        license="CC BY-NC-SA 3.0",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://search-data.ubfc.fr/imvia/FR-13002091000019-2024-04-09_Fall-Detection-Dataset.html",
        notes="190 staged videos across Coffee_room, Home, Lecture_room, and Office.",
    ),
    DatasetLicenseEntry(
        dataset="mcfd",
        domain="staged",
        license="Academic research only (see homepage)",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://www.iro.umontreal.ca/~labimage/Dataset/",
        notes="192 multi-view (8 cameras) staged videos.",
    ),
    DatasetLicenseEntry(
        dataset="up_fall",
        domain="staged",
        license="Academic research / citation required (see homepage)",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://sites.google.com/up.edu.mx/har-up/",
        notes="1,118 multi-view (2 cameras) staged videos.",
    ),
    DatasetLicenseEntry(
        dataset="cmdfall",
        domain="staged",
        license="Gated research-only (e-mail request to MICA)",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://www.mica.edu.vn/perso/Tran-Thi-Thanh-Hai/CMDFALL.html",
        notes="384 multi-view (7 Kinect views) videos; manual access request required.",
    ),
    DatasetLicenseEntry(
        dataset="OOPS",
        domain="wild",
        license="CC BY-NC-SA 4.0 (non-commercial research/educational only)",
        evaluation_allowed=True,
        redistribution_allowed=False,
        commercial_training_allowed=False,
        source_url="https://oops.cs.columbia.edu/data/",
        notes="818 genuine in-the-wild accident clips (OF-ItW). Strictly held out for final evaluation.",
    ),
)


def download_labels_and_splits(
    out_dir: Path,
    *,
    revision: str = OMNIFALL_HF_REVISION,
) -> list[str]:
    """Download pinned OmniFall label CSVs, split CSVs, and metadata via `huggingface_hub`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[str] = []
    all_files = (*OMNIFALL_LABEL_FILES, *OMNIFALL_METADATA_FILES, *OMNIFALL_SPLIT_FILES)
    for rel_path in all_files:
        local_dest = out_dir / rel_path
        if local_dest.is_file() and local_dest.stat().st_size > 0:
            downloaded.append(rel_path)
            continue
        cached = hf_hub_download(
            repo_id=OMNIFALL_HF_REPO,
            repo_type="dataset",
            filename=rel_path,
            revision=revision,
        )
        local_dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached, local_dest)
        downloaded.append(rel_path)
    return downloaded


def normalize_gmdcsa24_member_path(member_name: str) -> str | None:
    """Map an upstream GMDCSA24 archive member path to OmniFall's `Subject_N/{ADL,Fall}/NN` key."""
    # Example upstream: GMDCSA24-...-master/Subject 1/ADL/01.mp4
    # Example OmniFall: Subject_1/ADL/01
    norm = member_name.replace("\\", "/")
    if not norm.lower().endswith(".mp4"):
        return None
    m = re.search(r"Subject[\s_]+(\d+)/(ADL|Fall)/([^/]+)\.mp4$", norm, flags=re.IGNORECASE)
    if not m:
        return None
    subj_num = m.group(1)
    kind_raw = m.group(2).lower()
    kind = "ADL" if kind_raw == "adl" else "Fall"
    stem = m.group(3)
    return f"Subject_{subj_num}/{kind}/{stem}"


def _read_unique_label_paths(csv_path: Path) -> set[str]:
    paths: set[str] = set()
    if not csv_path.is_file():
        return paths
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            p = row.get("path", "").strip()
            if p:
                paths.add(p)
    return paths


def _read_split_paths(csv_path: Path) -> list[str]:
    if not csv_path.is_file():
        return []
    out: list[str] = []
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            p = row.get("path", "").strip()
            if p:
                out.append(p)
    return out


def fetch_gmdcsa24_videos(
    out_dir: Path,
    *,
    max_clips: int = 0,
    split_only: str | None = None,
) -> int:
    """Stream-extract MIT-licensed GMDCSA24 staged videos into `{out_dir}/GMDCSA24/video/`."""
    label_csv = out_dir / "labels" / "GMDCSA24.csv"
    valid_paths = _read_unique_label_paths(label_csv)
    if split_only == "test":
        test_cs = set(_read_split_paths(out_dir / "splits" / "cs" / "gmdcsa24" / "test.csv"))
        test_cv = set(_read_split_paths(out_dir / "splits" / "cv" / "gmdcsa24" / "test.csv"))
        valid_paths &= test_cs | test_cv

    video_root = out_dir / "GMDCSA24" / "video"
    video_root.mkdir(parents=True, exist_ok=True)

    existing = {p for p in valid_paths if (video_root / f"{p}.mp4").is_file()}
    if valid_paths and (
        len(existing) == len(valid_paths) or (max_clips > 0 and len(existing) >= max_clips)
    ):
        return len(existing)

    extracted = len(existing)
    req = urllib.request.Request(
        GMDCSA24_ARCHIVE_URL,
        headers={"User-Agent": "hearthguard-omnifall-eval/1.0"},
    )
    with (
        urllib.request.urlopen(req, timeout=120) as resp,
        tarfile.open(fileobj=resp, mode="r|gz") as tf,
    ):
        for member in tf:
            if not member.isfile():
                continue
            key = normalize_gmdcsa24_member_path(member.name)
            if key is None or (valid_paths and key not in valid_paths):
                continue
            dest = video_root / f"{key}.mp4"
            if dest.is_file() and dest.stat().st_size > 0:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".mp4.part")
            with tmp.open("wb") as out_fh:
                shutil.copyfileobj(src, out_fh)
            tmp.replace(dest)
            extracted += 1
            if max_clips > 0 and extracted >= max_clips:
                break
    return extracted


def select_stratified_of_syn_paths(
    out_dir: Path,
    *,
    max_clips: int,
    seed: int = 42,
    split: str = "test",
    indoor_preference: bool = True,
) -> list[str]:
    """Deterministically select a balanced OF-Syn clip list spanning classes, angles & ages."""
    split_csv = out_dir / "splits" / "syn" / "random" / f"{split}.csv"
    allowed_paths = set(_read_split_paths(split_csv))
    meta_csv = out_dir / "videos" / "metadata.csv"

    rows_by_category: dict[str, list[dict[str, str]]] = {}
    with meta_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            path = row.get("path", "").strip()
            if not path or (allowed_paths and path not in allowed_paths):
                continue
            cat = path.split("/", 1)[0]
            rows_by_category.setdefault(cat, []).append(row)

    if max_clips <= 0:
        return sorted(p for rows in rows_by_category.values() for r in rows for p in [r["path"]])

    rng = random.Random(seed)
    # Prioritize fall & fallen + key hard negatives (lying, lie_down, sitting, sit_down, stand_up, walking, standing)
    priority_cats = [
        "fall",
        "fallen",
        "lying",
        "lie_down",
        "sitting",
        "sit_down",
        "stand_up",
        "walking",
        "standing",
        "other",
    ]
    present_cats = [c for c in priority_cats if c in rows_by_category]
    for c in sorted(rows_by_category):
        if c not in present_cats:
            present_cats.append(c)

    # Give slightly more quota to `fall` and `fallen` (core HearthGuard target states)
    selected: list[str] = []
    seen: set[str] = set()

    def _score_row(r: dict[str, str]) -> tuple[int, int, float]:
        # Prefer indoor scenes and elderly/older adults first, while preserving diversity
        indoor_rank = 0 if (indoor_preference and r.get("environment_category") == "indoor") else 1
        age = r.get("age_group", "")
        age_rank = 0 if age == "elderly_65_plus" else (1 if age == "middle_aged_35_64" else 2)
        return (indoor_rank, age_rank, rng.random())

    # Round-robin across categories and camera elevations (`high`, `top`, `eye`, `low`)
    elevations = ("high", "top", "eye", "low")
    buckets: dict[str, list[dict[str, str]]] = {}
    for cat in present_cats:
        # Interleave elevations so every camera angle is represented
        by_elev: dict[str, list[dict[str, str]]] = {e: [] for e in elevations}
        other_elev: list[dict[str, str]] = []
        for r in rows_by_category[cat]:
            el = r.get("camera_elevation", "")
            if el in by_elev:
                by_elev[el].append(r)
            else:
                other_elev.append(r)
        for el in elevations:
            by_elev[el].sort(key=_score_row)
        other_elev.sort(key=_score_row)

        interleaved: list[dict[str, str]] = []
        max_len = max((len(v) for v in by_elev.values()), default=0)
        for idx in range(max_len):
            for el in elevations:
                if idx < len(by_elev[el]):
                    interleaved.append(by_elev[el][idx])
        interleaved.extend(other_elev)
        buckets[cat] = interleaved

    # Weight fall & fallen 2x in round-robin schedule
    schedule: list[str] = []
    for cat in present_cats:
        schedule.append(cat)
        if cat in ("fall", "fallen"):
            schedule.append(cat)

    cursors = {cat: 0 for cat in present_cats}
    while len(selected) < max_clips:
        progressed = False
        for cat in schedule:
            if len(selected) >= max_clips:
                break
            cur = cursors[cat]
            rows = buckets[cat]
            while cur < len(rows) and rows[cur]["path"] in seen:
                cur += 1
            if cur < len(rows):
                p = rows[cur]["path"]
                seen.add(p)
                selected.append(p)
                cursors[cat] = cur + 1
                progressed = True
        if not progressed:
            break

    return selected


def fetch_of_syn_videos(
    out_dir: Path,
    *,
    revision: str = OMNIFALL_HF_REVISION,
    max_clips: int = 80,
    seed: int = 42,
    split: str = "test",
) -> int:
    """Stream-extract selected OF-Syn AV1 videos directly from the pinned HF tar archive."""
    target_paths = select_stratified_of_syn_paths(
        out_dir, max_clips=max_clips, seed=seed, split=split
    )
    target_set = set(target_paths)
    video_root = out_dir / "of-syn" / "video"
    video_root.mkdir(parents=True, exist_ok=True)

    remaining = {
        p
        for p in target_set
        if not (
            (video_root / f"{p}.mp4").is_file() and (video_root / f"{p}.mp4").stat().st_size > 0
        )
    }
    if not remaining:
        return len(target_set)

    tar_url = hf_hub_url(
        repo_id=OMNIFALL_HF_REPO,
        filename="data_files/omnifall-synthetic_av1.tar",
        repo_type="dataset",
        revision=revision,
    )
    req = urllib.request.Request(
        tar_url,
        headers={"User-Agent": "hearthguard-omnifall-eval/1.0"},
    )
    extracted = len(target_set) - len(remaining)
    with (
        urllib.request.urlopen(req, timeout=180) as resp,
        tarfile.open(fileobj=resp, mode="r|") as tf,
    ):
        for member in tf:
            if not member.isfile():
                continue
            rel = member.name.lstrip("./")
            if not rel.endswith(".mp4"):
                continue
            key = rel[:-4]
            if key not in remaining:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            dest = video_root / f"{key}.mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".mp4.part")
            with tmp.open("wb") as out_fh:
                shutil.copyfileobj(src, out_fh)
            tmp.replace(dest)
            remaining.discard(key)
            extracted += 1
            if not remaining:
                break
    return extracted


def fetch_oops_itw_videos(
    out_dir: Path,
    *,
    max_clips: int = 40,
    split: str = "test",
    archive_url: str | None = None,
) -> int:
    """Stream-extract OOPS-Fall (OF-ItW) wild holdout clips without writing the 45GB archive."""
    mapping_csv = out_dir / "data_files" / "oops_video_mapping.csv"
    split_csv = out_dir / "splits" / "cs" / "OOPS" / f"{split}.csv"
    allowed_itw = set(_read_split_paths(split_csv))

    oops_to_itw: dict[str, str] = {}
    with mapping_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            oops_path = row["oops_path"].strip()
            itw_path = row["itw_path"].strip()
            itw_key = itw_path[:-4] if itw_path.endswith(".mp4") else itw_path
            if allowed_itw and itw_key not in allowed_itw:
                continue
            oops_to_itw[oops_path] = itw_key

    video_root = out_dir / "OOPS" / "video"
    video_root.mkdir(parents=True, exist_ok=True)

    existing = sum(
        1
        for k in oops_to_itw.values()
        if (video_root / f"{k}.mp4").is_file() and (video_root / f"{k}.mp4").stat().st_size > 0
    )
    if max_clips > 0 and existing >= max_clips:
        return existing
    if max_clips == 0 and existing == len(oops_to_itw):
        return existing

    src_url = archive_url or hf_hub_url(
        repo_id=OOPS_HF_MIRROR_REPO,
        filename="video_and_anns.tar.gz",
        repo_type="dataset",
        revision=OOPS_HF_MIRROR_REVISION,
    )
    req = urllib.request.Request(
        src_url,
        headers={"User-Agent": "hearthguard-omnifall-eval/1.0"},
    )
    extracted = existing
    with (
        urllib.request.urlopen(req, timeout=300) as resp,
        tarfile.open(fileobj=resp, mode="r|gz") as outer,
    ):
        for outer_member in outer:
            if not outer_member.name.endswith("video.tar.gz"):
                continue
            inner_stream = outer.extractfile(outer_member)
            if inner_stream is None:
                continue
            with tarfile.open(fileobj=inner_stream, mode="r|gz") as inner:
                for member in inner:
                    if not member.isfile():
                        continue
                    itw_key = oops_to_itw.get(member.name)
                    if itw_key is None:
                        continue
                    dest = video_root / f"{itw_key}.mp4"
                    if dest.is_file() and dest.stat().st_size > 0:
                        continue
                    src = inner.extractfile(member)
                    if src is None:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_suffix(".mp4.part")
                    with tmp.open("wb") as out_fh:
                        shutil.copyfileobj(src, out_fh)
                    tmp.replace(dest)
                    extracted += 1
                    if max_clips > 0 and extracted >= max_clips:
                        return extracted
            break
    return extracted


def write_omnifall_manifest(
    out_dir: Path,
    *,
    revision: str,
    fetched_counts: dict[str, int],
    seed: int,
) -> Path:
    """Write a local (gitignored) provenance manifest recording revision SHA and split counts."""
    manifest = {
        "hf_repo": OMNIFALL_HF_REPO,
        "hf_revision": revision,
        "oops_mirror_repo": OOPS_HF_MIRROR_REPO,
        "oops_mirror_revision": OOPS_HF_MIRROR_REVISION,
        "fetched_at_utc": datetime.now(UTC).isoformat(),
        "stratification_seed": seed,
        "video_counts": fetched_counts,
        "licenses": [asdict(entry) for entry in OMNIFALL_LICENSE_LEDGER],
        "redistribution_warning": (
            "Local/internal evaluation only. NEVER commit raw videos or redistribute "
            "CC-BY-NC-SA OmniFall/OOPS clips."
        ),
    }
    manifest_path = out_dir / "omnifall_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch pinned OmniFall labels, splits, and optional video splits for local eval"
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("eval/datasets/omnifall"),
        help="Destination directory (must remain gitignored)",
    )
    parser.add_argument(
        "--revision",
        default=OMNIFALL_HF_REVISION,
        help="Pinned Hugging Face commit SHA for simplexsigil2/omnifall",
    )
    parser.add_argument(
        "--splits",
        nargs="+",
        choices=("labels-only", "staged-gmdcsa24", "of-syn", "oops-itw", "all"),
        default=["labels-only"],
        help="Which components to download (default: labels-only)",
    )
    parser.add_argument(
        "--max-staged-clips",
        type=int,
        default=0,
        help="Max GMDCSA24 staged videos to extract (0 = all 160)",
    )
    parser.add_argument(
        "--staged-test-only",
        action="store_true",
        help="Extract only GMDCSA24 CS/CV test split clips",
    )
    parser.add_argument(
        "--max-syn-clips",
        type=int,
        default=80,
        help="Max stratified OF-Syn test videos to stream-extract (0 = all)",
    )
    parser.add_argument(
        "--max-oops-clips",
        type=int,
        default=40,
        help="Max OOPS-Fall (OF-ItW) wild holdout test videos to stream-extract (0 = all 818)",
    )
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    requested = set(args.splits)
    if "all" in requested:
        requested.update({"staged-gmdcsa24", "of-syn", "oops-itw"})

    label_files = download_labels_and_splits(args.out_dir, revision=args.revision)
    print(
        f"Synced {len(label_files)} OmniFall label/split/metadata files "
        f"(repo={OMNIFALL_HF_REPO}@{args.revision[:12]})"
    )

    counts: dict[str, int] = {}
    if "staged-gmdcsa24" in requested:
        n = fetch_gmdcsa24_videos(
            args.out_dir,
            max_clips=args.max_staged_clips,
            split_only="test" if args.staged_test_only else None,
        )
        counts["GMDCSA24"] = n
        print(f"Prepared {n} GMDCSA24 (OF-Staged, MIT) videos")

    if "of-syn" in requested:
        n = fetch_of_syn_videos(
            args.out_dir,
            revision=args.revision,
            max_clips=args.max_syn_clips,
            seed=args.seed,
            split="test",
        )
        counts["of-syn"] = n
        print(f"Prepared {n} OF-Syn (CC BY-NC-SA 4.0) stratified test videos")

    if "oops-itw" in requested:
        n = fetch_oops_itw_videos(
            args.out_dir,
            max_clips=args.max_oops_clips,
            split="test",
        )
        counts["OOPS"] = n
        print(f"Prepared {n} OOPS-Fall / OF-ItW (CC BY-NC-SA 4.0) wild holdout videos")

    manifest_path = write_omnifall_manifest(
        args.out_dir,
        revision=args.revision,
        fetched_counts=counts,
        seed=args.seed,
    )
    print(f"Wrote provenance manifest to {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
