"""Vosk 模型管理:下载、导入 ZIP、完整性校验。

对应 Android 版的 ModelManager.kt。
模型先在临时目录解压验证,再替换;安装失败时保留旧模型。
"""

from __future__ import annotations

import shutil
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

import requests

from .config import bundled_models_dir, models_dir

MAX_DOWNLOAD_BYTES = 2 * 1024 * 1024 * 1024
MAX_EXTRACT_BYTES = 4 * 1024 * 1024 * 1024
MAX_ZIP_ENTRIES = 100_000

_LOCK = threading.RLock()


@dataclass(frozen=True)
class ModelInfo:
    lang: str
    label: str
    url: str
    dir_name: str


MODELS = {
    "en": ModelInfo(
        "en", "英语", "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip", "vosk-model-en"
    ),
    "ja": ModelInfo(
        "ja", "日语", "https://alphacephei.com/vosk/models/vosk-model-small-ja-0.22.zip", "vosk-model-ja"
    ),
    "cn": ModelInfo(
        "cn", "中文", "https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip", "vosk-model-cn"
    ),
}


def info(lang: str) -> ModelInfo:
    if lang not in MODELS:
        raise ValueError(f"不支持的语言:{lang}")
    return MODELS[lang]


def model_dir(lang: str) -> Path:
    """返回模型目录;若上次切换中途退出,自动使用备份目录。"""
    target = models_dir() / info(lang).dir_name
    backup = models_dir() / (info(lang).dir_name + ".backup")
    with _LOCK:
        if not target.exists() and valid_model(backup):
            return backup
    return target


def valid_model(path: Path) -> bool:
    """Vosk 小模型的最小完整性判据。"""
    try:
        final_mdl = path / "am" / "final.mdl"
        return (
            final_mdl.is_file()
            and final_mdl.stat().st_size > 0
            and (path / "conf" / "mfcc.conf").is_file()
            and (path / "graph").is_dir()
        )
    except Exception:
        return False


def is_ready(lang: str) -> bool:
    return valid_model(model_dir(lang))


def status_text(lang: str) -> str:
    return f"{info(lang).label}模型" + ("已就绪 ✓" if is_ready(lang) else "未下载")


# --------------------------------------------------------------- 安装


def _install(lang: str, obtain: Callable[[Path], None]) -> Path:
    """obtain(zip_path) 负责把 ZIP 准备好,之后统一校验、安装。"""
    with _LOCK:
        target = models_dir() / info(lang).dir_name
        backup = models_dir() / (info(lang).dir_name + ".backup")
        staging = models_dir() / (info(lang).dir_name + ".install")
        zip_path = models_dir() / f"_download-{lang}.zip"
        try:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
            staging.mkdir(parents=True, exist_ok=True)
            obtain(zip_path)
            _extract(zip_path, staging)

            entries = list(staging.iterdir())
            root = entries[0] if len(entries) == 1 and entries[0].is_dir() else staging
            if not valid_model(root):
                raise RuntimeError("模型不完整:需要 am/final.mdl、conf/mfcc.conf 和 graph 目录")

            if target.exists():
                shutil.rmtree(backup, ignore_errors=True)
                target.rename(backup)
            try:
                if root == staging:
                    # 内容直接摊在 staging 里,只能整体搬过去
                    shutil.move(str(staging), str(target))
                else:
                    root.rename(target)
            except Exception as exc:
                if not target.exists() and backup.exists():
                    backup.rename(target)
                raise RuntimeError(f"模型安装失败,已保留旧模型:{exc}") from exc
            shutil.rmtree(backup, ignore_errors=True)
            return target
        finally:
            staging.mkdir(parents=True, exist_ok=True)
            shutil.rmtree(staging, ignore_errors=True)
            try:
                zip_path.unlink()
            except OSError:
                pass


def _extract(zip_path: Path, target: Path) -> None:
    prefix = str(target.resolve()) + str(Path("/"))
    total = 0
    count = 0
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            count += 1
            if count > MAX_ZIP_ENTRIES:
                raise RuntimeError("压缩包文件数量异常")
            out_path = (target / member.filename).resolve()
            if not str(out_path).startswith(prefix) and out_path != target.resolve():
                raise RuntimeError("模型压缩包包含非法路径")
            if member.is_dir():
                out_path.mkdir(parents=True, exist_ok=True)
                continue
            out_path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as src, open(out_path, "wb") as dst:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_EXTRACT_BYTES:
                        raise RuntimeError("解压内容超过 4GB 限制")
                    dst.write(chunk)


def download(
    lang: str,
    on_progress: Optional[Callable[[int], None]] = None,
    cancel: Optional[threading.Event] = None,
) -> Path:
    """从 Vosk 官方站点下载模型 ZIP 并安装。"""
    target_url = info(lang).url

    def obtain(zip_path: Path) -> None:
        with requests.get(target_url, stream=True, timeout=(15, 60)) as resp:
            if not 200 <= resp.status_code < 300:
                raise RuntimeError(f"下载失败 HTTP {resp.status_code}")
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            last_percent = -1
            with open(zip_path, "wb") as handle:
                for chunk in resp.iter_content(chunk_size=1 << 16):
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError("已取消")
                    if not chunk:
                        continue
                    got += len(chunk)
                    if got > MAX_DOWNLOAD_BYTES:
                        raise RuntimeError("文件超过 2GB 限制")
                    handle.write(chunk)
                    if on_progress and total > 0:
                        percent = min(99, got * 100 // total)
                        if percent != last_percent:
                            last_percent = percent
                            on_progress(percent)
            if total > 0 and got != total:
                raise RuntimeError("下载不完整,请重试")

    result = _install(lang, obtain)
    if on_progress:
        on_progress(100)
    return result


def import_zip(
    lang: str,
    zip_file: str | Path,
    on_progress: Optional[Callable[[int], None]] = None,
) -> Path:
    """从本地 ZIP 导入模型。"""
    source = Path(zip_file)

    def obtain(zip_path: Path) -> None:
        if on_progress:
            on_progress(10)
        shutil.copyfile(source, zip_path)
        if on_progress:
            on_progress(60)

    return _install(lang, obtain)


def remove(lang: str) -> None:
    with _LOCK:
        for path in (models_dir() / info(lang).dir_name, models_dir() / (info(lang).dir_name + ".backup")):
            shutil.rmtree(path, ignore_errors=True)


def bundled_zips() -> List[Path]:
    """项目 models/ 目录里现成的 ZIP,方便一键导入。"""
    folder = bundled_models_dir()
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("*.zip") if p.is_file())


def guess_lang_from_zip(zip_file: str | Path) -> Optional[str]:
    name = Path(zip_file).name.lower()
    if "ja" in name or "japan" in name:
        return "ja"
    if "-cn" in name or "chinese" in name or "zh" in name:
        return "cn"
    if "en" in name or "english" in name:
        return "en"
    return None
