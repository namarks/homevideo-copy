"""Find scene boundaries (camera stop/start, hard cuts) with PySceneDetect."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Scene:
    start: float  # seconds
    end: float  # seconds
    # Content-change score of the cut that opens this scene (higher = more
    # different from the previous frame). None for the first scene or when
    # unknown.
    cut_score: float | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


def detect_scenes(path: Path, *, threshold: float = 27.0) -> list[Scene]:
    """Return scenes covering the whole video, each with its opening cut score.

    Uses PySceneDetect's ContentDetector, which catches the hard cuts a camcorder
    makes when recording stops and restarts. ``threshold`` is the content-change
    score that counts as a cut (lower finds more cuts). Every cut is kept
    (min_scene_len=1); the minimum clip length is enforced afterwards in
    ``merge_short_scenes``.
    """
    from scenedetect import ContentDetector, SceneManager, StatsManager, open_video

    stats = StatsManager()
    manager = SceneManager(stats_manager=stats)
    manager.add_detector(ContentDetector(threshold=threshold, min_scene_len=1))
    manager.detect_scenes(open_video(str(path)))

    scenes = []
    for i, (start, end) in enumerate(manager.get_scene_list()):
        score = None
        if i > 0:
            value = stats.get_metrics(start.frame_num, [ContentDetector.FRAME_SCORE_KEY])[0]
            score = float(value) if value is not None else None
        scenes.append(Scene(_seconds(start), _seconds(end), score))
    return scenes


def _seconds(tc) -> float:
    # PySceneDetect 0.7 has a ``seconds`` property; 0.6 only ``get_seconds()``.
    value = getattr(tc, "seconds", None)
    return float(value) if value is not None else tc.get_seconds()


def merge_short_scenes(scenes: list[Scene], min_seconds: float) -> list[Scene]:
    """Fold every scene shorter than ``min_seconds`` into a neighbour.

    A short scene joins the neighbour across the weaker of its two cuts, i.e.
    the side it looks more like. So a brief first shot of a new recording joins
    that recording rather than the one before it. Without cut scores it joins
    its predecessor. Shortest scenes are merged first.
    """
    merged = list(scenes)
    while len(merged) > 1:
        short = [i for i, s in enumerate(merged) if s.duration < min_seconds]
        if not short:
            break
        i = min(short, key=lambda k: merged[k].duration)
        if i == 0:
            target = 1
        elif i == len(merged) - 1:
            target = i - 1
        else:
            before = merged[i].cut_score  # cut between i-1 and i
            after = merged[i + 1].cut_score  # cut between i and i+1
            if before is not None and after is not None and after < before:
                target = i + 1
            else:
                target = i - 1
        lo, hi = sorted((i, target))
        first, second = merged[lo], merged[hi]
        merged[lo : hi + 1] = [Scene(first.start, second.end, first.cut_score)]
    return merged
