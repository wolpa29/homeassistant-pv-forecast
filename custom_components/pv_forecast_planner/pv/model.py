"""Small, dependency-free numeric XGBoost inference for Home Assistant."""

from __future__ import annotations

import hashlib
import json
import math
from array import array
from pathlib import Path
from typing import Any

BACKEND_PYTHON = "python"
BACKEND_XGBOOST = "xgboost"
SUPPORTED_BACKENDS = {BACKEND_PYTHON, BACKEND_XGBOOST}
MAX_MODEL_BYTES = 192 * 1024 * 1024
MAX_METADATA_BYTES = 1024 * 1024
MAX_FEATURES = 4096


def model_fingerprint(model_dir: str | Path) -> str:
    """Identify both files, including in-place changes and atomic replacements."""
    version = []
    for name, limit in (
        ("features.json", MAX_METADATA_BYTES),
        ("model.json", MAX_MODEL_BYTES),
    ):
        path = Path(model_dir) / name
        info = path.stat()
        if not path.is_file() or not 0 < info.st_size <= limit:
            raise ValueError(
                f"{name} must be a non-empty regular file of at most {limit} bytes"
            )
        version.append(
            f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"
        )
    return "|".join(version)


def model_checksum(path: Path) -> str:
    """Bind new exports to their own feature metadata, even if dimensions match."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _float32(value: float) -> float:
    return array("f", [value])[0]


def _compact_tree(obj: dict[str, Any]) -> dict[str, Any]:
    """Discard training arrays during decoding, before the next tree is loaded."""
    if "left_children" not in obj:
        return obj
    if not isinstance(obj.get("default_left"), list):
        raise ValueError("Invalid tree shape")  # noqa: TRY004
    if any(obj.get("split_type", [])):
        raise ValueError("Categorical XGBoost splits are not supported")
    tree = {
        "left_children": array("i", obj["left_children"]),
        "right_children": array("i", obj["right_children"]),
        "default_left": bytes(obj["default_left"]),
        "split_indices": array("i", obj["split_indices"]),
        "split_conditions": array("f", obj["split_conditions"]),
    }
    length = len(tree["left_children"])
    if length == 0 or any(len(values) != length for values in tree.values()):
        raise ValueError("Invalid tree shape")
    # XGBoost always appends child nodes after their parent. Also reject loops.
    for index, (left, right) in enumerate(
        zip(tree["left_children"], tree["right_children"], strict=True)
    ):
        if not (
            (left == right == -1) or (index < left < length and index < right < length)
        ):
            raise ValueError("Invalid tree branch")
    if not all(map(math.isfinite, tree["split_conditions"])):
        raise ValueError("Non-finite model value")
    return tree


class PvForecastModel:
    """Read model and feature metadata as a matched pair."""

    def __init__(self, model_dir: str | Path, *, backend: str = BACKEND_PYTHON):
        self.model_dir = Path(model_dir)
        if backend not in SUPPORTED_BACKENDS:
            raise ValueError(f"Unsupported model backend: {backend}")
        self.backend = backend
        self.model: PurePythonXGBoostModel | XGBoostRuntimeModel | None = None
        self.metadata: dict[str, Any] | None = None

    def load(self) -> None:
        """Validate all runtime assumptions before publishing a model."""
        fingerprint = model_fingerprint(self.model_dir)
        self.load_metadata()
        model_path = self.model_dir / "model.json"
        if (
            "model_sha256" in self._meta
            and model_checksum(model_path) != self._meta["model_sha256"]
        ):
            raise ValueError(
                "model.json and features.json do not belong to the same export"
            )
        if self.backend == BACKEND_XGBOOST:
            loaded = XGBoostRuntimeModel.from_file(model_path)
        else:
            loaded = PurePythonXGBoostModel.from_file(model_path)
        if loaded.num_features != len(self.feature_columns):
            raise ValueError(
                "model.json and features.json use different feature counts"
            )
        if loaded.feature_names and loaded.feature_names != self.feature_columns:
            raise ValueError(
                "model.json and features.json use a different feature order"
            )
        if model_fingerprint(self.model_dir) != fingerprint:
            raise ValueError("Model changed while loading")
        self.model = loaded

    def load_metadata(self) -> None:
        """Read only supported versions of the feature schema."""
        features_path = self.model_dir / "features.json"
        if features_path.stat().st_size > MAX_METADATA_BYTES:
            raise ValueError("Feature metadata too large")
        try:
            with features_path.open(encoding="utf-8") as file:
                metadata = json.load(file)
        except RecursionError as err:
            raise ValueError("Malformed feature metadata") from err
        if not isinstance(metadata, dict):
            raise ValueError("Invalid feature metadata")  # noqa: TRY004
        columns = metadata.get("feature_columns")
        if not (
            isinstance(columns, list)
            and 0 < len(columns) <= MAX_FEATURES
            and all(
                isinstance(s, str)
                and s
                and s.split("_", 1)[0] not in {"", "date", "time", "timestamp"}
                for s in columns
            )
            and len(set(columns)) == len(columns)
        ):
            raise ValueError("Invalid feature column list")
        schema = metadata.get("feature_schema_version", 1)
        if isinstance(schema, bool) or schema not in (1, 2):
            raise ValueError("Unsupported weather feature schema")
        if any(
            isinstance(metadata.get(field), bool)
            for field in ("observed_peak_w", "safe_prediction_factor")
        ):
            raise ValueError("Power and forecast factor must be numbers")
        if metadata.get("model_objective", "reg:squarederror") != "reg:squarederror":
            raise ValueError("Unsupported prediction objective")
        try:
            peak = float(metadata["observed_peak_w"])
            factor = float(metadata.get("safe_prediction_factor", 0.9))
        except (KeyError, TypeError, OverflowError) as err:
            raise ValueError(
                "Invalid power or forecast factor in features.json"
            ) from err
        if not math.isfinite(peak) or peak <= 0 or not 0 <= factor <= 1:
            raise ValueError("Invalid power or forecast factor in features.json")
        self.metadata = metadata

    @property
    def _meta(self) -> dict[str, Any]:
        if self.metadata is None:
            self.load_metadata()
        assert self.metadata is not None
        return self.metadata

    @property
    def feature_columns(self) -> list[str]:
        return self._meta["feature_columns"]

    @property
    def observed_peak_w(self) -> float:
        return float(self._meta["observed_peak_w"])

    @property
    def safe_prediction_factor(self) -> float:
        return float(self._meta.get("safe_prediction_factor", 0.9))

    @property
    def feature_schema_version(self) -> int:
        return int(self._meta.get("feature_schema_version", 1))

    def predict(self, feature_matrix: list[list[float]]) -> list[float]:
        if self.model is None:
            self.load()
        assert self.model is not None
        if any(len(row) != self.model.num_features for row in feature_matrix):
            raise ValueError("Feature count does not match model")
        predictions = self.model.predict(feature_matrix)
        if not all(map(math.isfinite, predictions)):
            raise ValueError("Non-finite PV prediction")
        return [max(0.0, value) for value in predictions]


class PurePythonXGBoostModel:
    """Support numeric, single-target gbtree models with squared-error loss."""

    def __init__(
        self, base_score: float, trees: list[dict], num_features: int, names: list[str]
    ):
        self.base_score = base_score
        self.trees = trees
        self.num_features = num_features
        self.feature_names = names

    @classmethod
    def from_file(cls, model_path: str | Path) -> PurePythonXGBoostModel:
        try:
            with Path(model_path).open(encoding="utf-8") as file:
                learner = json.load(file, object_hook=_compact_tree)["learner"]
            if learner["objective"]["name"] != "reg:squarederror":
                raise ValueError("Unsupported XGBoost objective")
            booster = learner["gradient_booster"]
            params = learner["learner_model_param"]
            if booster["name"] != "gbtree" or int(params.get("num_target", 1)) != 1:
                raise ValueError("Expected single-target XGBoost gbtree")
            count = int(params["num_feature"])
            score = str(params["base_score"]).strip()
            base_score = _float32(float(score.removeprefix("[").removesuffix("]")))
            trees = booster["model"]["trees"]
            if (
                not isinstance(trees, list)
                or not trees
                or not math.isfinite(base_score)
            ):
                raise ValueError("Invalid XGBoost model")
            for tree in trees:
                if not isinstance(tree["left_children"], array):
                    raise ValueError("Missing tree nodes")  # noqa: TRY004
                indices = tree["split_indices"]
                if min(indices) < 0 or max(indices) >= count:
                    raise ValueError("Invalid split feature index")
            return cls(base_score, trees, count, learner.get("feature_names", []))
        except (
            KeyError,
            TypeError,
            IndexError,
            OverflowError,
            RecursionError,
            AttributeError,
        ) as err:
            raise ValueError("Malformed numeric XGBoost model") from err

    def predict(self, feature_matrix: list[list[float]]) -> list[float]:
        return [self.predict_row(row) for row in feature_matrix]

    def predict_row(self, features: list[float]) -> float:
        # XGBoost casts both the input matrix and the JSON thresholds to float32.
        # A double comparison can follow a different branch at exact boundaries.
        row = array("f", features)
        total = array("f", [self.base_score])
        for tree in self.trees:
            left = tree["left_children"]
            right = tree["right_children"]
            indices = tree["split_indices"]
            values = tree["split_conditions"]
            node = 0
            while left[node] != -1:
                value = row[indices[node]]
                go_left = (
                    tree["default_left"][node]
                    if math.isnan(value)
                    else value < values[node]
                )
                node = left[node] if go_left else right[node]
            total[0] += values[node]
        return total[0]


class XGBoostRuntimeModel:
    """Optional reference used for offline training and comparisons only."""

    def __init__(self, model: Any, dmatrix_cls: Any) -> None:
        self.model = model
        self.dmatrix_cls = dmatrix_cls
        self.num_features = model.num_features()
        self.feature_names = model.feature_names

    @classmethod
    def from_file(cls, model_path: str | Path) -> XGBoostRuntimeModel:
        from xgboost import Booster, DMatrix

        model = Booster()
        model.load_model(model_path)
        return cls(model, DMatrix)

    def predict(self, feature_matrix: list[list[float]]) -> list[float]:
        matrix = self.dmatrix_cls(feature_matrix, feature_names=self.feature_names)
        return [float(value) for value in self.model.predict(matrix)]
