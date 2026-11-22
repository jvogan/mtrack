"""Stand-ins for the optional microscope reader packages.

Each fake answers only the attributes mtrack._microscope reads, with known
pixels and metadata, so the microscope loaders are tested with no reader
installed and no sample file. A plane's pixels encode where it came from:
``plane_value(t, z, c, p)`` plus a fixed spatial ramp, so a test that reads the
wrong time point, z plane, channel or position sees the wrong numbers.
"""

from __future__ import annotations

import itertools
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np


def plane_value(t: int = 0, z: int = 0, c: int = 0, p: int = 0) -> int:
    return 1 + 1000 * t + 100 * z + 10 * c + p


def plane(t: int, z: int, c: int, p: int, shape: tuple[int, int], dtype: Any = np.uint16) -> np.ndarray:
    ramp = (np.arange(shape[0] * shape[1]).reshape(shape) % 7).astype(np.int64)
    return (ramp + plane_value(t, z, c, p)).astype(dtype)


def stack(axes: str, shape: tuple[int, ...], p: int = 0, dtype: Any = np.uint16) -> np.ndarray:
    """The whole array a fake image holds, in ``axes`` order."""
    sizes = dict(zip(axes, shape))
    yx = (sizes["Y"], sizes["X"])
    outer = [a for a in axes if a not in "YX"]
    out = np.empty(shape, dtype=dtype)
    for index in itertools.product(*[range(sizes[a]) for a in outer]):
        where = dict(zip(outer, index))
        selector = tuple(where[a] if a in where else slice(None) for a in axes)
        out[selector] = plane(where.get("T", 0), where.get("Z", 0), where.get("C", 0), p, yx, dtype)
    return out


# --------------------------------------------------------------------------
# nd2
# --------------------------------------------------------------------------


@dataclass
class ND2Spec:
    sizes: dict[str, int]
    calibrated: tuple[bool, bool, bool] = (True, True, True)
    calibration: tuple[float, float, float] = (0.1, 0.1, 1.0)
    period_ms: Optional[float] = None
    ne_time_loop: bool = False
    position_names: Optional[list[str]] = None
    times_ms: Optional[Callable[[int, int, int, int], float]] = None
    dtype: Any = np.uint16
    rgb: bool = False
    frames: Optional[np.ndarray] = None
    legacy: bool = False
    chunkmap: Optional[dict[bytes, tuple[int, int]]] = None
    compressed: bool = False
    #: Header attributes that differ from the ones ``sizes`` and ``dtype`` give.
    attributes: dict[str, Any] = field(default_factory=dict)
    reads: list[int] = field(default_factory=list)


class _Loop:
    def __init__(self, **parameters: Any) -> None:
        self.parameters = types.SimpleNamespace(**parameters)


class TimeLoop(_Loop):
    pass


class NETimeLoop(_Loop):
    pass


class XYPosLoop(_Loop):
    pass


class ZStackLoop(_Loop):
    pass


def fake_nd2(registry: dict[str, ND2Spec]) -> types.ModuleType:
    """A module named nd2 whose ND2File serves the specs in ``registry`` by file name."""
    module = types.ModuleType("nd2")
    module.__version__ = "0.12.0"

    class ND2File:
        def __init__(self, path: Any) -> None:
            self.spec = registry[Path(path).name]
            self._loops = [a for a in self.spec.sizes if a not in ("C", "Y", "X", "S")]

        def __enter__(self) -> "ND2File":
            return self

        def __exit__(self, *exc: Any) -> None:
            self.close()

        def close(self) -> None:
            pass

        @property
        def sizes(self) -> dict[str, int]:
            return dict(self.spec.sizes)

        @property
        def is_legacy(self) -> bool:
            return self.spec.legacy

        @property
        def attributes(self) -> Any:
            sizes, itemsize = self.spec.sizes, np.dtype(self.spec.dtype).itemsize
            components = sizes.get("C", 1) * sizes.get("S", 1)
            return types.SimpleNamespace(**{
                "compressionType": "lossless" if self.spec.compressed else None,
                "heightPx": sizes.get("Y"), "widthPx": sizes.get("X"),
                "widthBytes": sizes.get("X", 0) * components * itemsize,
                "componentCount": components, "channelCount": sizes.get("C", 1),
                "bitsPerComponentInMemory": 8 * itemsize,
                "sequenceCount": len(self.loop_indices),
                **self.spec.attributes,
            })

        @property
        def _rdr(self) -> Any:
            if self.spec.chunkmap is None:
                raise AttributeError("no chunk map")
            return types.SimpleNamespace(chunkmap=self.spec.chunkmap)

        @property
        def frame_count(self) -> int:
            return len(self.loop_indices)

        @property
        def dtype(self) -> Any:
            return np.dtype(self.spec.dtype)

        @property
        def loop_indices(self) -> tuple[dict[str, int], ...]:
            ranges = [range(self.spec.sizes[a]) for a in self._loops]
            return tuple(dict(zip(self._loops, index)) for index in itertools.product(*ranges))

        def _coords(self, seq: int) -> dict[str, int]:
            return self.loop_indices[seq]

        def read_frame(self, seq: int) -> np.ndarray:
            self.spec.reads.append(seq)
            where = self._coords(seq)
            sizes = self.spec.sizes
            yx = (sizes["Y"], sizes["X"])
            t, z, p = where.get("T", 0), where.get("Z", 0), where.get("P", 0)
            if self.spec.frames is not None:
                return np.asarray(self.spec.frames[t])
            if self.spec.rgb:
                return np.stack([plane(t, z, s, p, yx, self.spec.dtype) for s in range(sizes["S"])], axis=-1)
            if "C" in sizes:
                return np.stack([plane(t, z, c, p, yx, self.spec.dtype) for c in range(sizes["C"])])
            return plane(t, z, 0, p, yx, self.spec.dtype)

        @property
        def metadata(self) -> Any:
            volume = types.SimpleNamespace(
                axesCalibrated=self.spec.calibrated, axesCalibration=self.spec.calibration
            )
            n_c = self.spec.sizes.get("C", 1)
            return types.SimpleNamespace(
                channels=[types.SimpleNamespace(volume=volume) for _ in range(n_c)]
            )

        @property
        def experiment(self) -> list[Any]:
            loops: list[Any] = []
            for letter in self._loops:
                count = self.spec.sizes[letter]
                if letter == "T":
                    if self.spec.ne_time_loop:
                        loops.append(NETimeLoop(periods=[]))
                    else:
                        loops.append(TimeLoop(periodMs=self.spec.period_ms or 0.0))
                elif letter == "P":
                    names = self.spec.position_names or [""] * count
                    loops.append(XYPosLoop(points=[types.SimpleNamespace(name=n) for n in names]))
                elif letter == "Z":
                    loops.append(ZStackLoop(stepUm=1.0))
            return loops

        def frame_metadata(self, seq: int) -> Any:
            if self.spec.times_ms is None:
                return {}
            where = self._coords(seq)
            n_c = self.spec.sizes.get("C", 1)
            return types.SimpleNamespace(channels=[
                types.SimpleNamespace(time=types.SimpleNamespace(relativeTimeMs=self.spec.times_ms(
                    where.get("T", 0), where.get("Z", 0), c, where.get("P", 0))))
                for c in range(n_c)
            ])

    module.ND2File = ND2File
    return module


# --------------------------------------------------------------------------
# tifffile, as the .lsm opener sees it
# --------------------------------------------------------------------------


@dataclass
class LSMSpec:
    axes: str
    shape: tuple[int, ...]
    voxel_x: float = 0.1e-6
    voxel_y: float = 0.1e-6
    time_interval: float = 0.0
    time_stamps: Optional[list[float]] = None
    name: str = "lsm image"
    dtype: Any = np.uint16
    is_lsm: bool = True


def fake_lsm_tifffile(spec: LSMSpec) -> type:
    """A stand-in for tifffile.TiffFile that serves one LSM image."""

    data_by_position: dict[int, np.ndarray] = {}
    sizes = dict(zip(spec.axes, spec.shape))

    def full_array() -> np.ndarray:
        if "P" not in spec.axes:
            return stack(spec.axes, spec.shape, dtype=spec.dtype)
        p_axis = spec.axes.index("P")
        inner_axes = spec.axes.replace("P", "")
        inner_shape = tuple(v for a, v in zip(spec.axes, spec.shape) if a != "P")
        parts = [stack(inner_axes, inner_shape, p=p, dtype=spec.dtype) for p in range(sizes["P"])]
        return np.stack(parts, axis=p_axis)

    class Series:
        axes = spec.axes
        shape = spec.shape
        dtype = np.dtype(spec.dtype)
        name = spec.name
        pages = None
        keyframe = None
        dataoffset = None

        def asarray(self) -> np.ndarray:
            return full_array()

    class FakeTiffFile:
        def __init__(self, path: Any, **_: Any) -> None:
            self.is_lsm = spec.is_lsm
            self.lsm_metadata = {
                "VoxelSizeX": spec.voxel_x,
                "VoxelSizeY": spec.voxel_y,
                "TimeIntervall": spec.time_interval,
                "TimeStamps": None if spec.time_stamps is None else np.asarray(spec.time_stamps),
                "Name": spec.name,
            } if spec.is_lsm else None
            self.series = [Series()]
            self.filehandle = types.SimpleNamespace(is_file=False)
            self.byteorder = "<"

        def __enter__(self) -> "FakeTiffFile":
            return self

        def __exit__(self, *exc: Any) -> None:
            pass

    FakeTiffFile.series_type = Series
    return FakeTiffFile



# --------------------------------------------------------------------------
# czifile
# --------------------------------------------------------------------------


@dataclass
class CZIScene:
    dims: str
    shape: tuple[int, ...]
    starts: dict[str, int] = field(default_factory=dict)
    name: str = "Scene 0"
    scale_m: tuple[float, float] = (1e-7, 1e-7)
    t_scale_s: Optional[float] = None
    plane_times_s: Optional[Callable[[int, int, int], float]] = None
    mosaic_tiles: int = 0
    dtype: Any = np.uint16
    p: int = 0


@dataclass
class CZISpec:
    scenes: list[CZIScene]
    attachment_s: Optional[list[float]] = None
    selections: list[dict[str, Any]] = field(default_factory=list)


def fake_czifile(registry: dict[str, CZISpec]) -> types.ModuleType:
    """A module named czifile serving the specs in ``registry`` by file name.

    Selection follows czifile: absolute coordinates; output axes are the
    unselected non-spatial axes in file order, then the selected ones in
    keyword order (an int drops its axis), then Y, X.
    """
    module = types.ModuleType("czifile")
    module.__version__ = "2026.11.12"
    epoch = np.datetime64("2026-01-01T00:00:00", "ns")

    class Entry:
        def __init__(self, scene: CZIScene, where: dict[str, int], mosaic: int) -> None:
            self.dims = tuple(where) + ("Y", "X")
            self.start = tuple(where.values()) + (0, 0)
            self.mosaic_index = mosaic
            self.is_pyramid = False
            self._scene, self._where = scene, where

        def read_segment_data(self, czi: Any) -> Any:
            scene = self._scene
            if scene.plane_times_s is None:
                return types.SimpleNamespace(datetime=None)
            rel = {a: self._where[a] - scene.starts.get(a, 0) for a in self._where}
            seconds = scene.plane_times_s(rel.get("C", 0), rel.get("Z", 0), rel.get("T", 0))
            if seconds is None:  # a subblock that records no acquisition time
                return types.SimpleNamespace(datetime=None)
            return types.SimpleNamespace(datetime=epoch + np.timedelta64(int(round(seconds * 1e9)), "ns"))

    class Image:
        def __init__(self, spec: CZISpec, scene: CZIScene) -> None:
            self._spec, self._scene = spec, scene
            self.dims = tuple(scene.dims)
            self.shape = tuple(scene.shape)
            self.start = tuple(scene.starts.get(a, 0) for a in scene.dims)
            self.dtype = np.dtype(scene.dtype)
            self.name = scene.name
            units = {"X": "meter", "Y": "meter"}
            scales: dict[str, float] = {"X": scene.scale_m[0], "Y": scene.scale_m[1]}
            if scene.t_scale_s is not None:
                scales["T"] = scene.t_scale_s
                units["T"] = "second"
            self.coord_scales, self.coord_units = scales, units

        @property
        def directory_entries(self) -> list[Any]:
            scene = self._scene
            outer = [a for a in scene.dims if a not in "YX"]
            sizes = dict(zip(scene.dims, scene.shape))
            entries = []
            for index in itertools.product(*[range(sizes[a]) for a in outer]):
                where = {a: i + scene.starts.get(a, 0) for a, i in zip(outer, index)}
                for tile in range(max(1, scene.mosaic_tiles)):
                    entries.append(Entry(scene, where, tile if scene.mosaic_tiles else -1))
            return entries

        def _data(self) -> np.ndarray:
            return stack(self._scene.dims, self._scene.shape, p=self._scene.p, dtype=self._scene.dtype)

        def __call__(self, **selection: Any) -> Any:
            self._spec.selections.append(dict(selection))
            scene, data = self._scene, self._data()
            dims = list(scene.dims)
            index: list[Any] = []
            for axis in dims:
                if axis in "YX" or axis not in selection or selection[axis] is None:
                    index.append(slice(None))
                    continue
                value, start = selection[axis], scene.starts.get(axis, 0)
                index.append(value - start if isinstance(value, int) else [v - start for v in value])
            # Apply one axis at a time so list selectors do not broadcast together.
            out, kept = data, list(dims)
            for axis, sel in zip(dims, index):
                position = kept.index(axis)
                if isinstance(sel, int):
                    out = np.take(out, sel, axis=position)
                    kept.remove(axis)
                elif isinstance(sel, list):
                    # czifile returns the whole extent a list spans, gaps included.
                    out = np.take(out, list(range(min(sel), max(sel) + 1)), axis=position)
            unselected = [a for a in kept if a not in "YX" and a not in selection]
            chosen = [a for a in selection if a in kept]
            order = unselected + chosen + [a for a in kept if a in "YX"]
            out = np.transpose(out, [kept.index(a) for a in order])
            # CziFile squeezes by default: every axis of size 1 leaves the output.
            out = out.reshape(tuple(n for n in out.shape if n != 1) or (1,))
            return types.SimpleNamespace(asarray=lambda maxworkers=None: out)

    class CziFile:
        def __init__(self, path: Any) -> None:
            self.spec = registry[Path(path).name]

        def __enter__(self) -> "CziFile":
            return self

        def __exit__(self, *exc: Any) -> None:
            pass

        @property
        def scenes(self) -> dict[int, Any]:
            return {i: Image(self.spec, scene) for i, scene in enumerate(self.spec.scenes)}

        @property
        def timestamps(self) -> Optional[np.ndarray]:
            return None if self.spec.attachment_s is None else np.asarray(self.spec.attachment_s)

    module.CziFile = CziFile
    return module


# --------------------------------------------------------------------------
# liffile
# --------------------------------------------------------------------------


@dataclass
class LIFImageSpec:
    dims: str
    shape: tuple[int, ...]
    name: str = "Series001"
    path: str = "Series001"
    length_m: tuple[float, float] = (1.0e-5, 1.0e-5)
    t_length_s: Optional[float] = None
    plane_times_s: Optional[Callable[[int, int, int], float]] = None
    is_flim: bool = False
    dtype: Any = np.uint16
    p: int = 0
    frames_read: list[dict[str, int]] = field(default_factory=list)


def fake_liffile(registry: dict[str, list[LIFImageSpec]]) -> types.ModuleType:
    """A module named liffile serving the image lists in ``registry`` by file name."""
    import xml.etree.ElementTree as ET

    module = types.ModuleType("liffile")
    module.__version__ = "2026.11.12"
    dim_ids = {"X": 1, "Y": 2, "Z": 3, "T": 4}
    epoch = np.datetime64("2026-01-01T00:00:00", "ms")

    class Image:
        def __init__(self, spec: LIFImageSpec) -> None:
            self.spec = spec
            self.name, self.path = spec.name, spec.path
            self.dims, self.shape = tuple(spec.dims), tuple(spec.shape)
            self.dtype = np.dtype(spec.dtype)
            self.is_flim = spec.is_flim
            sizes = dict(zip(spec.dims, spec.shape))
            root = ET.Element("Element")
            dims_el = ET.SubElement(ET.SubElement(ET.SubElement(ET.SubElement(root, "Data"), "Image"),
                                                  "ImageDescription"), "Dimensions")
            for letter, dim_id in dim_ids.items():
                if letter not in sizes:
                    continue
                if letter == "T":
                    if spec.t_length_s is None:
                        continue
                    length, unit = spec.t_length_s, "s"
                else:
                    length = {"X": spec.length_m[0], "Y": spec.length_m[1]}.get(letter, 1e-6)
                    unit = "m"
                ET.SubElement(dims_el, "DimensionDescription", {
                    "DimID": str(dim_id), "NumberOfElements": str(sizes[letter]),
                    "Origin": "0", "Length": repr(length), "Unit": unit,
                    "BytesInc": "2", "BitInc": "0",
                })
            self.xml_element = root

        @property
        def timestamps(self) -> Optional[np.ndarray]:
            spec = self.spec
            if spec.plane_times_s is None:
                return None
            sizes = dict(zip(spec.dims, spec.shape))
            outer = [a for a in spec.dims if a not in "YX"]
            values = []
            for index in itertools.product(*[range(sizes[a]) for a in outer]):
                where = dict(zip(outer, index))
                seconds = spec.plane_times_s(where.get("C", 0), where.get("Z", 0), where.get("T", 0))
                if seconds is None:  # a plane missing from the stamp table
                    continue
                values.append(epoch + np.timedelta64(int(round(seconds * 1000)), "ms"))
            return np.asarray(values, dtype="datetime64[ms]")

        def frame(self, **indices: int) -> np.ndarray:
            self.spec.frames_read.append(dict(indices))
            sizes = dict(zip(self.spec.dims, self.spec.shape))
            return plane(indices.get("T", 0), indices.get("Z", 0), indices.get("C", 0), self.spec.p,
                         (sizes["Y"], sizes["X"]), self.spec.dtype)

    class LifFile:
        def __init__(self, path: Any) -> None:
            self.specs = registry[Path(path).name]

        def __enter__(self) -> "LifFile":
            return self

        def __exit__(self, *exc: Any) -> None:
            pass

        @property
        def images(self) -> list[Any]:
            return [Image(spec) for spec in self.specs]

    module.LifFile = LifFile
    return module


# --------------------------------------------------------------------------
# oiffile
# --------------------------------------------------------------------------


@dataclass
class OIFSpec:
    axes: str                       # settings order, ending in YX, e.g. "TZCYX"
    shape: tuple[int, ...]
    width_convert: Any = 0.1        # Reference Image Parameter WidthConvertValue
    height_convert: Any = 0.1
    x_end: Any = None               # Axis X EndPosition; default spans MaxSize - 1 pixels
    y_end: Any = None
    t_end_ms: Optional[float] = None
    plane_times_ms: Optional[Callable[[int], float]] = None
    missing: tuple[tuple[int, ...], ...] = ()
    dtype: Any = np.uint16
    reads: list[str] = field(default_factory=list)
    x_unit: str = "um"              # Axis X UnitName and WidthUnit
    y_unit: str = "um"              # Axis Y UnitName and HeightUnit


def fake_oiffile(registry: dict[str, OIFSpec]) -> types.ModuleType:
    """A module named oiffile serving the specs in ``registry`` by file name."""
    import io as _io

    import tifffile

    module = types.ModuleType("oiffile")
    module.__version__ = "2026.10.15"

    class OifFile:
        def __init__(self, path: Any) -> None:
            spec = self.spec = registry[Path(path).name]
            sizes = dict(zip(spec.axes, spec.shape))
            self.axes, self.shape = spec.axes, tuple(spec.shape)
            self.dtype = np.dtype("u2")
            seq = spec.axes[:-2]
            indices, files = [], []
            for index in itertools.product(*[range(sizes[a]) for a in seq]):
                if index in spec.missing:
                    continue
                indices.append(index)
                files.append("s_" + "".join(f"{a}{i + 1:03d}" for a, i in zip(seq, index)) + ".tif")
            self._by_name = dict(zip(files, indices))
            self.series = (types.SimpleNamespace(axes=seq, indices=tuple(indices), _files=files),)
            axes_settings: dict[str, Any] = {}
            for number, letter in enumerate(spec.axes):
                entry: dict[str, Any] = {"AxisCode": letter, "MaxSize": sizes[letter], "StartPosition": 0.0}
                if letter == "X":
                    entry.update(EndPosition=spec.x_end if spec.x_end is not None
                                 else 0.1 * (sizes["X"] - 1), UnitName=spec.x_unit)
                elif letter == "Y":
                    entry.update(EndPosition=spec.y_end if spec.y_end is not None
                                 else 0.1 * (sizes["Y"] - 1), UnitName=spec.y_unit)
                elif letter == "T":
                    entry.update(EndPosition=spec.t_end_ms or 0.0, UnitName="ms", Interval=0)
                axes_settings[f"Axis {number} Parameters Common"] = entry
            self.mainfile = {
                "Reference Image Parameter": {
                    "WidthConvertValue": spec.width_convert, "WidthUnit": spec.x_unit,
                    "HeightConvertValue": spec.height_convert, "HeightUnit": spec.y_unit,
                },
                **axes_settings,
            }

        def __enter__(self) -> "OifFile":
            return self

        def __exit__(self, *exc: Any) -> None:
            pass

        def _plane(self, name: str) -> np.ndarray:
            where = dict(zip(self.spec.axes[:-2], self._by_name[name]))
            sizes = dict(zip(self.spec.axes, self.spec.shape))
            return plane(where.get("T", 0), where.get("Z", 0), where.get("C", 0), 0,
                         (sizes["Y"], sizes["X"]), self.spec.dtype)

        def asarray(self, name: str) -> np.ndarray:
            self.spec.reads.append(name)
            return self._plane(name)

        def open_file(self, name: str) -> Any:
            if name.endswith(".pty"):
                where = dict(zip(self.spec.axes[:-2], self._by_name[name[:-4] + ".tif"]))
                if self.spec.plane_times_ms is None:
                    raise FileNotFoundError(name)
                t_axis = self.spec.axes.index("T")
                text = (f"[Axis {t_axis} Parameters]\r\n"
                        f"AbsPositionValue={self.spec.plane_times_ms(where.get('T', 0))}\r\n")
                return _io.BytesIO(text.encode("utf-16"))
            buffer = _io.BytesIO()
            tifffile.imwrite(buffer, self._plane(name))
            buffer.seek(0)
            return buffer

    class SettingsFile(dict):
        """The INI-like settings FluoView writes, as oiffile parses them."""

        def __init__(self, handle: Any, name: Optional[str] = None) -> None:
            super().__init__()
            section: Optional[str] = None
            for line in handle.read().decode("utf-16").splitlines():
                line = line.strip()
                if line.startswith("[") and line.endswith("]"):
                    section = line[1:-1]
                    self[section] = {}
                elif "=" in line and section is not None:
                    key, value = line.split("=", 1)
                    try:
                        self[section][key] = float(value)
                    except ValueError:
                        self[section][key] = value

    module.OifFile = OifFile
    module.SettingsFile = SettingsFile
    return module
