"""A bird finder (YOLOX) answer shared by the server's decode_birds and the
browser's findBirds tests, so both read it the same way.

The answer has 8400 rows of 85 numbers: x, y offsets in a grid cell, log
width and height in cells, the chance of an object, then the 80 COCO classes
(14 is "bird"). Rows 0 to 6399 are the stride-8 grid (80 x 80), then stride 16
(40 x 40), then stride 32 (20 x 20). Only the rows below are non-zero.
"""
import math

import numpy as np


def row(x, y, logw, logh, obj, classes):
    values = [x, y, logw, logh, obj] + [0.0] * 80
    for cls, p in classes.items():
        values[5 + cls] = p
    return values


FINDER_ROWS = {
    # Stride 8, cell (10, 20): a bird scored 0.9 x 0.8 = 0.72, 32 x 16 pixels at (84, 162)
    20 * 80 + 10: row(0.5, 0.25, math.log(4), math.log(2), 0.9, {14: 0.8}),
    # The next cell: the same bird again, less sure (0.4), overlapping it by 0.6: dropped
    20 * 80 + 11: row(0.5, 0.25, math.log(4), math.log(2), 0.8, {14: 0.5}),
    # Stride 32, cell (5, 5): another bird, 0.5 x 0.5 = 0.25, 32 x 32 pixels at (160, 160)
    6400 + 1600 + 5 * 20 + 5: row(0.0, 0.0, 0.0, 0.0, 0.5, {14: 0.5}),
    # Too faint to count (0.05)
    6400 + 3 * 40 + 3: row(0.0, 0.0, 0.0, 0.0, 0.5, {14: 0.1}),
    # A person, not a bird
    100: row(0.5, 0.5, 1.0, 1.0, 0.99, {0: 0.99, 14: 0.01}),
}

# What both decoders should find, surest first, in the 640 copy's pixels
FINDER_BIRDS = [
    {"score": 0.72, "box": [68.0, 154.0, 100.0, 170.0]},
    {"score": 0.25, "box": [144.0, 144.0, 176.0, 176.0]},
]


def finder_output() -> np.ndarray:
    out = np.zeros((1, 8400, 85), dtype=np.float32)
    for index, values in FINDER_ROWS.items():
        out[0, index] = values
    return out
