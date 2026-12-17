"""Pydantic data models shared across services and HTTP API."""

from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class DriveInfo(BaseModel):
    mountpoint: str
    device: str
    label: str = ""
    fstype: str = ""
    is_removable: bool = False
    total_bytes: int = 0
    free_bytes: int = 0
    role: Literal["boot", "roms", "combined", "unknown"] = "unknown"
    detected_profile_id: Optional[str] = None
    dtb_count: int = 0
    rom_folders_matched: int = 0
    notes: list[str] = Field(default_factory=list)


HardwareFamilyLiteral = Literal[
    "original_r36s",
    "r36_variants",
    "clone_k36",
    "soysauce_y3506",
    "clone_g80c",
    "incompatible_fake",
    "ambiguous",
    "unknown",
]


class DtbFileReport(BaseModel):
    filename: str
    path: str
    size_bytes: int
    md5: str
    sha256: str
    match_type: Literal["exact_md5", "fdt_panel_hash", "heuristic", "ambiguous", "unknown"] = "unknown"
    hardware_family: HardwareFamilyLiteral = "unknown"
    candidate_families: list[str] = Field(default_factory=list)
    classification: str = "Unknown Hardware"
    panel_name: str = "Unidentified Panel"
    detected_strings: list[str] = Field(default_factory=list)
    panel_drivers: list[str] = Field(default_factory=list)
    panel_init_md5: str = ""
    fdt_compatible: list[str] = Field(default_factory=list)
    fdt_model: str = ""
    pmic: str = ""
    is_active_boot_dtb: bool = True
    notes: str = ""
    pr_snippet: dict = Field(default_factory=dict)


class OsCompatibilityItem(BaseModel):
    id: str
    name: str
    status: Literal["recommended", "compatible", "incompatible", "caution"]
    summary: str
    homepage: str
    profile_id: str
    reason: str = ""


class HardwareDiagnosticReport(BaseModel):
    boot_path: str
    hardware_family: HardwareFamilyLiteral = "unknown"
    candidate_families: list[str] = Field(default_factory=list)
    classification: str = "No boot partition analyzed"
    panel_summary: str = "Unknown"
    installed_os: str = ""
    detected_os_family: str = "unknown"
    confidence: Literal["high", "medium", "low"] = "low"
    confidence_level: Literal["verified", "probable", "ambiguous", "unknown"] = "unknown"
    evidence_source: str = "no_dtb"
    destructive_actions_allowed: bool = False
    builtin_selectors: list[str] = Field(default_factory=list)
    partition_hints: list[str] = Field(default_factory=list)
    dtb_files: list[DtbFileReport] = Field(default_factory=list)
    compatibility_matrix: list[OsCompatibilityItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class SystemSummary(BaseModel):
    id: str
    name: str
    folder: str
    full_path: str
    exists: bool
    game_count: int
    scraped_count: int
    issues_count: int
    extensions: list[str]
    libretro_system: str = ""
    manufacturer: str = "Outros"
    unidentified: bool = False
    detected_by: str = "catalog"
    icon_id: str = ""
    release_year: int = 0
    requires_bios: bool = False
    bios_files: list[str] = Field(default_factory=list)
    bios_status: Literal["not_required", "ok", "missing"] = "not_required"
    supported_os: list[str] = Field(default_factory=list)


class GameItem(BaseModel):
    id: str
    system_id: str
    system_name: str = ""
    filename: str
    title: str
    path: str
    relative_path: str
    system_relative_path: str = ""
    subfolder: str = ""
    size_bytes: int
    extension: str
    has_cover: bool = False
    cover_relative_path: Optional[str] = None
    description: str = ""
    genre: str = ""
    developer: str = ""
    release_year: str = ""
    favorite: bool = False
    hidden: bool = False
    issues: list[str] = Field(default_factory=list)


class ScrapeResult(BaseModel):
    game_filename: str
    system_id: str
    success: bool
    matched_name: str = ""
    cover_relative_path: Optional[str] = None
    source_url: Optional[str] = None
    message: str = ""


class PortMasterItem(BaseModel):
    slug: str
    zip_name: str
    title: str
    description: str = ""
    instructions: str = ""
    genres: list[str] = Field(default_factory=list)
    porters: list[str] = Field(default_factory=list)
    rtr: bool = False
    r36s_compatible: bool = True
    runtimes: list[str] = Field(default_factory=list)
    min_glibc: str = ""
    items: list[str] = Field(default_factory=list)
    data_target_subpath: str = ""
    download_url: str = ""
    md5: str = ""
    size_bytes: int = 0
    date_added: str = ""
    date_updated: str = ""
    rating: float = 0.0
    total_ratings: int = 0
    cover_url: Optional[str] = None
    screenshot_url: Optional[str] = None
    installed: bool = False
    installed_path: Optional[str] = None
    has_leftover_files: bool = False
    needs_data_files: bool = False
    log_issue: Optional[str] = None
    glibc_warning: Optional[str] = None
