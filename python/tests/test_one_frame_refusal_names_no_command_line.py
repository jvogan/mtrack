"""The one-frame refusal reaches an assistant that has tools, not a shell or
Python: it names the axes to give, not a flag or a keyword."""
from __future__ import annotations

import numpy as np
import pytest

import mtrack


def test_one_frame_refusal_names_no_command_line():
    with pytest.raises(ValueError) as refused:
        mtrack.track(np.zeros((1, 32, 32), dtype=np.float32), axes="TYX", pixel_size_um=0.1, frame_interval_s=1.0)
    message = str(refused.value)
    assert "give its axes, for example TYX" in message
    assert "--axes" not in message and "Python" not in message
