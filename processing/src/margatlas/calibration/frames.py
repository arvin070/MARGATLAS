"""Coordinate frames and angle conventions (single source of truth; see docs/CALIBRATION.md).

Frames
------
* **Device (D)** — Android sensor frame: x right, y up, z out of the screen (natural orientation).
* **Camera (C)** — OpenCV: x right in the image, y down in the image, z forward along the optical axis.
  Image pixels: origin top-left of the decoded, rotation-applied frame; u right, v down.
* **Vehicle (V)** — x forward, y left, z up; origin on the road surface directly below the camera centre.
* **Ground board (B)** — checkerboard: x along columns, y along rows, z = 0 on the board plane.

Angles (camera optical axis relative to the vehicle / road plane, degrees)
---------------------------------------------------------------------------
* pitch θ: elevation of the optical axis above the road plane; + = nose up (forward-looking cameras on
  vehicles are typically slightly negative).
* roll φ: with u = road-plane normal ("up") expressed in camera coordinates, φ = atan2(u · x_C, u · (−y_C)),
  i.e. + when world-up appears tilted towards image-right. Identical to the M02 Kotlin MountGeometry
  definition applied to gravity.
* yaw ψ: rotation of the optical axis about vehicle z, + towards the left.

R_vehicle_from_camera = Rz(ψ) · Ry(−θ) · Rx(−φ) · R_base, with R_base mapping camera axes onto a
level, forward-looking camera (z_C → x_V, x_C → −y_V, y_C → −z_V).
"""

from __future__ import annotations

import numpy as np

R_BASE = np.array([[0.0, 0.0, 1.0], [-1.0, 0.0, 0.0], [0.0, -1.0, 0.0]])  # columns: x_C, y_C, z_C in V


def rx(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], float)


def ry(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], float)


def rz(a: float) -> np.ndarray:
    c, s = np.cos(a), np.sin(a)
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]], float)


def r_vehicle_from_camera(pitch_deg: float, roll_deg: float, yaw_deg: float = 0.0) -> np.ndarray:
    return rz(np.radians(yaw_deg)) @ ry(-np.radians(pitch_deg)) @ rx(-np.radians(roll_deg)) @ R_BASE


def angles_from_up_in_camera(u_cam: np.ndarray) -> tuple[float, float]:
    """(pitch_deg, roll_deg) of the camera from the 'up' unit vector expressed in camera coordinates."""
    u = np.asarray(u_cam, float) / np.linalg.norm(u_cam)
    pitch = np.degrees(np.arcsin(np.clip(u[2], -1, 1)))
    roll = np.degrees(np.arctan2(u[0], -u[1]))
    return float(pitch), float(roll)


def angles_from_r_vehicle_from_camera(R: np.ndarray) -> tuple[float, float, float]:
    """Inverse of r_vehicle_from_camera: (pitch, roll, yaw) in degrees."""
    up_cam = R.T @ np.array([0.0, 0.0, 1.0])
    pitch, roll = angles_from_up_in_camera(up_cam)
    z_v = R @ np.array([0.0, 0.0, 1.0])  # optical axis in vehicle frame
    yaw = np.degrees(np.arctan2(z_v[1], z_v[0]))
    return pitch, roll, float(yaw)


def r_device_from_camera(display_rotation_deg: int) -> np.ndarray:
    """Rear camera, frames shown upright for the given display rotation (columns: x_C, y_C, z_C in D).

    Assumes the decoded video frames are upright for the operator (CameraX applies the rotation for the
    target rotation; M03 decodes with rotation metadata applied). The rear camera looks along −z_D.
    """
    cols = {
        0: ((1, 0, 0), (0, -1, 0)),  # portrait: image right = +x_D, image down = −y_D
        90: ((0, -1, 0), (-1, 0, 0)),  # landscape, device top to the left
        180: ((-1, 0, 0), (0, 1, 0)),
        270: ((0, 1, 0), (1, 0, 0)),  # landscape, device top to the right
    }
    if display_rotation_deg not in cols:
        raise ValueError("display rotation must be 0, 90, 180 or 270")
    x, y = (np.array(c, float) for c in cols[display_rotation_deg])
    return np.column_stack([x, y, np.cross(x, y)])


def camera_angles_from_gravity(accel_device: np.ndarray, display_rotation_deg: int) -> tuple[float, float]:
    """Camera pitch/roll relative to gravity from an accelerometer reading at rest (device frame, m/s^2).
    At rest the accelerometer measures +g along 'up'."""
    up_dev = np.asarray(accel_device, float)
    up_cam = r_device_from_camera(display_rotation_deg).T @ up_dev
    return angles_from_up_in_camera(up_cam)
