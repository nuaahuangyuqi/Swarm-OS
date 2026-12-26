from typing import Literal

from pydantic import Field, model_validator

from . import Wire

Frame = Literal["WGS84", "LOCAL_ENU"]
Geometry = Literal["point", "polyline", "polygon"]
SpatialType = Literal["none", Geometry]


class WGS84Point(Wire):
    lat_deg: float = Field(ge=-90, le=90)
    lon_deg: float = Field(ge=-180, le=180)


class LocalENUPoint(Wire):
    x_e_m: float = Field(allow_inf_nan=False)
    y_n_m: float = Field(allow_inf_nan=False)


class ENUOrigin(WGS84Point):
    alt_amsl_m: float | None = None


class LocalFrameOffset(Wire):
    dx_m: float = 0
    dy_m: float = 0
    dz_m: float = 0
    dyaw_rad: float = 0


class SpatialInput(Wire):
    frame: Frame
    type: SpatialType
    points: list[dict]

    @model_validator(mode="after")
    def check_points(self):
        count = len(self.points)
        if ((self.type == "none" and count != 0) or (self.type == "point" and count != 1)
                or (self.type == "polyline" and count < 2)
                or (self.type == "polygon" and (count < 3 or self.points[0] == self.points[-1]))):
            raise ValueError(f"{self.type} 点数不符或首尾重复")
        point = WGS84Point if self.frame == "WGS84" else LocalENUPoint
        for item in self.points:
            point.model_validate(item)
        return self


class MapOverlay(Wire):
    overlay_id: str
    source: str
    label: str
    frame: Frame
    geometry_type: Geometry
    points: list[dict]
    style: dict | None = None

    @model_validator(mode="after")
    def check_geometry(self):
        SpatialInput(frame=self.frame, type=self.geometry_type, points=self.points)
        return self
