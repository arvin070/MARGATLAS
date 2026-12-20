"""M18 redaction of evidence imagery (synthetic images): the focus box is preserved and everything else is made
unrecognisable, detector boxes are blurred even inside the focus box, road-band fallback, invalid inputs. The
recall of face / plate detectors on real road imagery is NOT tested here (no labelled data)."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from margatlas.privacy.redact import redact, redact_jpeg


def textured(h=360, w=640, seed=0):
    rng = np.random.default_rng(seed)
    return rng.integers(0, 256, (h, w, 3), dtype=np.uint8)


def local_detail(img, y0, y1, x0, x1):
    g = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(float)
    return float(np.abs(np.diff(g, axis=1)).mean())


def test_focus_box_kept_and_everything_else_unrecognisable():
    img = textured()
    out, rep = redact(img, keep_box=(300, 200, 360, 240), detector=lambda _: [])
    assert rep.mode.startswith("focus")
    assert np.array_equal(out[205:235, 305:355], img[205:235, 305:355])  # defect region untouched
    assert local_detail(out, 0, 100, 0, 200) < 0.1 * local_detail(img, 0, 100, 0, 200)  # sky / sides: no detail left
    assert local_detail(out, 300, 360, 500, 640) < 0.1 * local_detail(img, 300, 360, 500, 640)


def test_detector_boxes_blurred_even_inside_focus():
    img = textured()
    face = (310, 205, 330, 225, "face")
    out, rep = redact(img, keep_box=(300, 200, 360, 240), detector=lambda _: [face])
    assert rep.faces == 1 and rep.plates == 0
    assert local_detail(out, 207, 223, 312, 328) < 0.3 * local_detail(img, 207, 223, 312, 328)
    assert np.array_equal(out[232:238, 345:358], img[232:238, 345:358])  # rest of the focus box kept


def test_road_band_fallback_without_box():
    img = textured()
    out, rep = redact(img, None, detector=lambda _: [(10, 300, 60, 330, "plate")])
    assert rep.mode.startswith("road_band") and rep.plates == 1
    assert local_detail(out, 0, 150, 0, 640) < 0.1 * local_detail(img, 0, 150, 0, 640)  # above the horizon band
    assert np.array_equal(out[250:300, 200:440], img[250:300, 200:440])  # road surface ahead kept


def test_jpeg_round_trip_and_invalid_inputs():
    ok, buf = cv2.imencode(".jpg", textured())
    data, rep = redact_jpeg(buf.tobytes(), (300, 200, 360, 240))
    assert data[:2] == b"\xff\xd8" and "detector=" in rep.header()
    with pytest.raises(ValueError):
        redact_jpeg(b"not an image")
    with pytest.raises(ValueError):
        redact(textured(), keep_box=(50, 50, 10, 10))
    with pytest.raises(ValueError):
        redact(np.zeros((0, 0, 3), np.uint8))


def test_detector_availability_is_reported_honestly():
    from margatlas.privacy.redact import cascades

    _, rep = redact(textured(), (300, 200, 360, 240))
    expected = bool(cascades()["face"] or cascades()["plate"])
    assert rep.detector_available is expected
    assert ("detector=available" in rep.header()) is expected
