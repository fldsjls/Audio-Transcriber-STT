"""Run the ordinary transcription workflow for one source or a queue."""

import os
from dataclasses import dataclass

from . import downloader, media_probe, summarizer, translator
from .subtitles import read_embedded_transcript
from .transcriber import TRANSLATE_FALLBACK, supports_translate


@dataclass(frozen=True)
class TranscriptionSource:
    mode: str
    value: str
    meta: dict | None = None
    cover: object | None = None


@dataclass
class TranscriptionOutcome:
    result: dict | None
    summary: str | None
    meta: dict
    cover: object | None
    source_ref: tuple[str, str]
    original_segments: list[dict] | None
    error: str | None = None
    cancelled: bool = False
    model: str | None = None


def process_sources(sources, settings, *, transcriber, out_dir, read_source, progress_cb,
                    log_cb, cancel_check, on_started, on_outcome, on_segment, on_device):
    """Apply one settings snapshot sequentially and report each attempted source."""
    pending = tuple(sources)
    settings = dict(settings)
    loaded_model = None
    for index, source in enumerate(pending):
        if cancel_check():
            break
        on_started(index)
        outcome = TranscriptionOutcome(
            result=None, summary=None, meta=dict(source.meta or {}), cover=source.cover,
            source_ref=(source.mode.lower(), source.value), original_segments=None,
        )

        def report(fraction, status):
            prefix = f"{index + 1}/{len(pending)} · " if len(pending) > 1 else ""
            overall = None if fraction is None else (index + fraction) / len(pending)
            progress_cb(overall, prefix + status)

        def phase(start, end):
            def report_phase(fraction, status):
                if cancel_check():
                    raise InterruptedError
                position = None if fraction is None else start + (end - start) * fraction
                report(position, status)
            return report_phase

        stage = "读取来源"
        try:
            if source.mode == "URL":
                if not outcome.meta:
                    report(None, "正在读取来源信息…")
                    meta, outcome.cover, _ = read_source("URL", source.value)
                    outcome.meta = dict(meta)
                outcome.source_ref = ("url", outcome.meta.get("webpage_url") or source.value)
                log_cb(f"来源：{outcome.meta.get('title')}（{outcome.meta.get('platform') or '链接'}）")
                if cancel_check():
                    raise InterruptedError
                stage = "下载音频"
                report(None, "正在下载音频…")
                audio_path = downloader.download_audio(
                    source.value, os.path.join(out_dir, "downloads"), progress_cb=phase(0, 0.2),
                    on_format=lambda format_id: outcome.meta.update(audio_format_id=format_id),
                )
                log_cb(f"音频已下载：{os.path.basename(audio_path)}")
                initial_progress = 0.2
            else:
                audio_path = source.value
                if not os.path.isfile(audio_path):
                    raise FileNotFoundError("找不到该文件。")
                if source.mode == "Local":
                    stamp = media_probe.media_stamp(audio_path)
                    if outcome.meta.get("media_stamp") != stamp or outcome.meta.get("kind") not in ("Audio", "Video"):
                        info = media_probe.probe_media(audio_path, cancel_check=cancel_check, inspect_subtitles=False)
                        outcome.meta.update(info, media_stamp=stamp)
                        outcome.meta["platform"] = info["kind"]
                    outcome.source_ref = (outcome.meta["kind"].lower(), source.value)
                outcome.meta.setdefault("title", os.path.basename(audio_path))
                log_cb(f"本地文件：{audio_path}")
                initial_progress = 0

            if cancel_check():
                raise InterruptedError
            result = None
            if outcome.source_ref[0] == "video" or (source.mode == "Local" and outcome.meta.get("has_subtitle_tracks")):
                stage = "读取内嵌字幕"
                report(None, "正在检查内嵌字幕…")
                result = read_embedded_transcript(audio_path, language=settings["language"],
                                                  cancel_check=cancel_check)
                if result and (settings.get("out_lang") == "en" and result.get("language") != "en"
                               and outcome.meta.get("has_audio", result["has_audio"])
                               and not summarizer.engine_available(settings["engine"])):
                    outcome.original_segments = [dict(segment) for segment in result["segments"]]
                    log_cb("已保留内嵌原文字幕，所选 CLI 不可用，改用 Whisper 翻译音轨为英语。")
                    result = None
            if cancel_check():
                raise InterruptedError
            if result is None and loaded_model is None:
                stage = "加载模型"
                model = settings["model"]
                if settings.get("out_lang") == "en" and not supports_translate(model):
                    model = TRANSLATE_FALLBACK
                    log_cb(f"使用 {model} 执行 Whisper 英语翻译。")
                report(None, f"正在加载模型 {model}…")
                device = transcriber.load(model, settings["device"], log_cb=log_cb)
                loaded_model = model
                on_device(device)
            if cancel_check():
                raise InterruptedError

            if result is None:
                outcome.model = loaded_model
                stage = "转录"
            _finish_source(
                audio_path, outcome, settings, result=result, transcriber=transcriber, phase=phase, report=report,
                initial_progress=initial_progress, log_cb=log_cb, cancel_check=cancel_check,
                on_segment=lambda text: on_segment(index, text),
            )
        except InterruptedError as exc:
            if not cancel_check():
                outcome.error = f"{stage}失败：{exc}" if str(exc) else f"{stage}已中断。"
            else:
                outcome.cancelled = True
        except Exception as exc:
            if cancel_check():
                outcome.cancelled = True
            else:
                outcome.error = f"{stage}失败：{exc}"

        if outcome.error:
            log_cb(f"错误：{outcome.error}")
        on_outcome(index, outcome)
        if outcome.cancelled or cancel_check() or (loaded_model is None and stage == "加载模型"):
            break
        report(1.0, "处理结束。" if outcome.error else "已完成。")


def _finish_source(audio_path, outcome, settings, *, result, transcriber, phase, report, initial_progress,
                   log_cb, cancel_check, on_segment):
    out_lang = settings.get("out_lang")
    from_subtitles = result is not None
    native_translate = out_lang == "en" and not from_subtitles
    agent_translate = bool(out_lang and not native_translate)
    do_summary = settings["do_summary"]
    transcript_end = 0.65 if agent_translate or do_summary else 1.0
    translation_end = 0.82 if do_summary else 1.0

    if from_subtitles:
        label = f"已读取 {len(result['segments'])} 条内嵌字幕。"
        report(transcript_end, label)
        log_cb(label)
        result = {**result, "transcript_source": "embedded_subtitles"}
    else:
        if native_translate:
            log_cb("正在使用 Whisper 内置翻译转为英语。")
        report(initial_progress, "正在翻译为英语…" if native_translate else "正在转录…")
        result = transcriber.transcribe(
            audio_path, language=settings["language"], translate=native_translate,
            segment_cb=lambda _start, _end, text: on_segment(text),
            progress_cb=phase(initial_progress, transcript_end), cancel_check=cancel_check, log_cb=log_cb,
        )
    if cancel_check():
        # Backends can return collected fragments when cancelled mid-transcription.
        raise InterruptedError
    if native_translate:
        result["translated_to"] = "en"
    else:
        outcome.original_segments = [dict(segment) for segment in result["segments"]]
    outcome.result = result
    if not from_subtitles:
        log_cb(f"转录完成，共 {len(result['segments'])} 段，"
               f"语言：{translator.lang_name(result.get('language')) or '未识别'}")

    stage = "翻译"
    try:
        if agent_translate:
            detected = (result.get("language") or "").lower()
            if detected == out_lang:
                label = "字幕" if from_subtitles else "转录文字"
                log_cb(f"{label}已经是{translator.lang_name(out_lang)}，直接使用原文。")
            else:
                report(transcript_end, f"正在翻译为{translator.lang_name(out_lang)}…")
                segments = translator.translate_segments(
                    result["segments"], out_lang, engine=settings["engine"], model=settings.get("ai_model"),
                    progress_cb=phase(transcript_end, translation_end),
                    log_cb=log_cb, cancel_check=cancel_check,
                )
                if cancel_check():
                    raise InterruptedError
                outcome.result = {
                    **result, "segments": segments, "translated_to": out_lang,
                    "text": " ".join(item["text"] for item in segments).strip(),
                }
        stage = "生成摘要"
        if do_summary:
            start = translation_end if agent_translate else transcript_end
            report(start, f"正在使用 {settings['engine']} 生成摘要…")
            summary = summarizer.summarize(
                outcome.result["segments"], engine=settings["engine"], detail=settings["detail"],
                model=settings.get("ai_model"),
                progress_cb=phase(start, 1), log_cb=log_cb, cancel_check=cancel_check,
            )
            if cancel_check():
                raise InterruptedError
            outcome.summary = summary
    except Exception as exc:
        if cancel_check():
            raise InterruptedError from exc
        outcome.error = f"{stage}失败：{exc}"
