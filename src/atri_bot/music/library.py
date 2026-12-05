"""本地成品歌曲清单、导入与语音发送前的音频规整；每首歌曲就是一个音频文件。"""

from __future__ import annotations

import hashlib
import os
import re
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

from atri_shared.runtime.paths import MUSIC_ROOT, VOICE_CACHE_DIR


AUDIO_EXTENSIONS = {".wav", ".flac", ".mp3", ".ogg", ".m4a", ".aac", ".opus"}
NON_SONG_ARTIFACT_NAMES = {"execute", "function", "tool", "assistant", "none", "null", "unknown"}

_WAVE_FORMAT_PCM = 0x0001
_WAVE_FORMAT_IEEE_FLOAT = 0x0003
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE
# 语音发送副本缓存在语音缓存区，不污染 data/music 里的成品。
VOICE_SEND_CACHE = VOICE_CACHE_DIR / "music-send"


@dataclass(frozen=True)
class Song:
    title: str
    path: Path


def song_catalog(root: Path = MUSIC_ROOT) -> list[Song]:
    """只列出 data/music 直属的成品音频，不读子目录或音频内容。"""
    if not root.is_dir():
        return []
    return [
        Song(path.stem.strip(), path.resolve())
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold())
        if path.is_file()
        and path.suffix.lower() in AUDIO_EXTENSIONS
        and path.stem.strip().casefold() not in NON_SONG_ARTIFACT_NAMES
    ]


def save_song(filename: str, data: bytes, *, root: Path = MUSIC_ROOT) -> Path:
    """WebUI 导入成品；保留同名文件，写完后才加入歌单。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in AUDIO_EXTENSIONS:
        raise ValueError("仅支持 WAV、FLAC、MP3、OGG、M4A、AAC 或 OPUS")
    if not data:
        raise ValueError("歌曲文件为空")
    stem = re.sub(r'[\\/:*?"<>|]+', "_", Path(filename).stem)
    stem = re.sub(r"\s+", " ", stem).strip(" ._")[:80]
    if not stem or stem.casefold() in {"con", "prn", "aux", "nul"}:
        raise ValueError("歌曲名称不能为空或为 Windows 保留名称")
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{stem}{suffix}"
    counter = 2
    while target.exists():
        target = root / f"{stem}_{counter}{suffix}"
        counter += 1
    temporary = target.with_suffix(target.suffix + ".uploading")
    temporary.write_bytes(data)
    temporary.replace(target)
    return target.resolve()


@dataclass(frozen=True)
class _WaveInfo:
    container: int
    format_tag: int
    channels: int
    sample_rate: int
    bits: int
    data_offset: int
    data_size: int


def _read_wave_info(path: Path) -> _WaveInfo | None:
    """只读 RIFF 头，取出真正的编码、位深与 data 区间；读不懂就返回 None。"""

    try:
        with path.open("rb") as handle:
            header = handle.read(12)
            if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return None
            parsed: tuple[int, int, int, int] | None = None
            while True:
                chunk = handle.read(8)
                if len(chunk) < 8:
                    return None
                chunk_id, size = struct.unpack("<4sI", chunk)
                if chunk_id == b"fmt ":
                    body = handle.read(size)
                    if len(body) < 16:
                        return None
                    container, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
                    tag = container
                    # 扩展头前 2 字节是有效位深，紧随的 GUID 低 16 位才是真正的编码。
                    if container == _WAVE_FORMAT_EXTENSIBLE and len(body) >= 26:
                        tag = struct.unpack("<H", body[24:26])[0]
                    parsed = (container, tag, channels, rate, bits)
                    if size & 1:
                        handle.seek(1, os.SEEK_CUR)
                elif chunk_id == b"data":
                    if parsed is None:
                        return None
                    container, tag, channels, rate, bits = parsed
                    return _WaveInfo(
                        container=container,
                        format_tag=tag,
                        channels=channels,
                        sample_rate=rate,
                        bits=bits,
                        data_offset=handle.tell(),
                        data_size=size,
                    )
                else:
                    handle.seek(size + (size & 1), os.SEEK_CUR)
    except OSError:
        return None


def _to_pcm16(raw: bytes, info: _WaveInfo) -> bytes:
    """把整型/浮点采样统一压成 16bit 小端 PCM。"""

    width = info.bits // 8
    if info.bits % 8 or width not in (1, 2, 3, 4):
        return b""
    if info.format_tag == _WAVE_FORMAT_PCM:
        if info.bits == 16:
            return raw
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            import audioop  # 整数位深互转；纯 C 实现，37MB 文件也很快。

        return audioop.lin2lin(raw, width, 2)
    if info.format_tag == _WAVE_FORMAT_IEEE_FLOAT and info.bits in (32, 64):
        import numpy

        samples = numpy.frombuffer(raw, dtype="<f4" if info.bits == 32 else "<f8")
        return (numpy.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
    return b""


def prepare_qq_voice(path: Path, *, cache_dir: Path = VOICE_SEND_CACHE) -> Path:
    """返回能直接交给 OneBot 发送的语音路径。

    NapCat 转 silk 时只认标准 16bit PCM 等常见容器：24bit、浮点或
    ``WAVE_FORMAT_EXTENSIBLE`` 包着的 WAV 会整条失败（“语音转换失败”）。
    这里把这类文件转成 16bit PCM 的缓存副本，原成品保持不动。
    """

    path = Path(path).resolve()
    if path.suffix.lower() != ".wav":
        return path
    info = _read_wave_info(path)
    if info is None:
        return path
    if (
        info.container == _WAVE_FORMAT_PCM
        and info.format_tag == _WAVE_FORMAT_PCM
        and info.bits == 16
        and info.channels in (1, 2)
    ):
        return path
    if info.format_tag not in (_WAVE_FORMAT_PCM, _WAVE_FORMAT_IEEE_FLOAT):
        return path
    if info.channels not in (1, 2) or not info.sample_rate:
        return path

    stat = path.stat()
    digest = hashlib.sha1(
        f"{path}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")
    ).hexdigest()[:12]
    target = cache_dir / f"{path.stem[:60]}-{digest}.wav"
    if target.is_file() and target.stat().st_size > 44:
        return target

    with path.open("rb") as handle:
        handle.seek(info.data_offset)
        raw = handle.read(info.data_size)
    pcm = _to_pcm16(raw, info)
    if not pcm:
        return path

    cache_dir.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    with wave.open(str(temporary), "wb") as writer:
        writer.setnchannels(info.channels)
        writer.setsampwidth(2)
        writer.setframerate(info.sample_rate)
        writer.writeframes(pcm)
    temporary.replace(target)
    return target
