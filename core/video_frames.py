"""Timestamp-aware frame decoding shared by local video workflows."""

from math import floor


_ATTACHED_PICTURE = 0x0400  # AV_DISPOSITION_ATTACHED_PIC


def primary_video_stream(container):
    """Return the first playable video track, skipping embedded cover artwork."""
    return next((stream for stream in container.streams.video
                 if not ((getattr(stream, "disposition", 0) or 0) & _ATTACHED_PICTURE)), None)


def playback_origin(container, stream):
    """Absolute timestamp represented by playback time zero, in seconds."""
    if container.start_time is not None:
        return container.start_time / 1_000_000
    if stream.start_time is not None and stream.time_base:
        return float(stream.start_time * stream.time_base)
    return 0.0


def presentation_time(frame, origin):
    """Frame time on the media playback clock, or None without a PTS."""
    if frame.pts is None or not frame.time_base:
        return None
    return max(0.0, float(frame.pts * frame.time_base) - origin)


def seek_before(container, stream, seconds):
    """Seek backwards to a video keyframe, using the playback clock."""
    origin = playback_origin(container, stream)
    absolute = origin + max(0.0, float(seconds))
    if stream.time_base:
        offset = floor(absolute / float(stream.time_base))
        container.seek(offset, stream=stream, backward=True, any_frame=False)
    else:
        container.seek(floor(absolute * 1_000_000), backward=True, any_frame=False)


def frame_at_time(container, stream, seconds):
    """Decode the frame displayed at seconds and return its actual playback PTS."""
    target = max(0.0, float(seconds))
    seek_before(container, stream, target)
    return next(frames_at_times(container, stream, [target]), None)


def frames_at_times(container, stream, times):
    """Yield (playback PTS, frame) for sorted playback times in a single decode."""
    targets = iter(times)
    target = next(targets, None)
    if target is None:
        return
    origin = playback_origin(container, stream)
    previous = None
    for frame in container.decode(stream):
        time = presentation_time(frame, origin)
        if time is None:
            continue
        while target is not None and time > target + 1e-9:
            yield previous or (time, frame)
            target = next(targets, None)
        if target is None:
            return
        previous = (time, frame)
    if previous:
        while target is not None:
            yield previous
            target = next(targets, None)
