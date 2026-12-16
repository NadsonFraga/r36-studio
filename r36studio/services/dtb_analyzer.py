"""DTB (Device Tree Blob) analyzer, Original vs Clone classifier, and backup service."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from r36studio.models import (
    DtbFileReport,
    HardwareDiagnosticReport,
    OsCompatibilityItem,
)
from r36studio.paths import get_backups_dir, get_database_dir


def _hash_file(path: Path) -> tuple[str, str]:
    md5 = hashlib.md5()
    sha256 = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            md5.update(chunk)
            sha256.update(chunk)
    return md5.hexdigest().lower(), sha256.hexdigest().lower()


def _extract_ascii_strings(data: bytes, min_len: int = 4) -> str:
    tokens = re.findall(rb"[ -~]{" + str(min_len).encode() + rb",}", data)
    return "\n".join(t.decode("ascii", errors="ignore") for t in tokens)


class DtbAnalyzer:
    def __init__(self, database_dir: Optional[Path] = None) -> None:
        self.database_dir = database_dir or get_database_dir()
        self.signatures: dict[str, Any] = {}
        self.os_catalog: list[dict[str, Any]] = []
        self.reload()

    def reload(self) -> None:
        sig_path = self.database_dir / "dtb_signatures.json"
        if sig_path.exists():
            with sig_path.open("r", encoding="utf-8") as fh:
                self.signatures = json.load(fh)
        else:
            self.signatures = {
                "known_hashes": [],
                "filename_heuristics": [],
                "binary_string_heuristics": [],
                "panel_driver_tokens": [],
            }

        cat_path = self.database_dir / "os_catalog.json"
        if cat_path.exists():
            with cat_path.open("r", encoding="utf-8") as fh:
                self.os_catalog = json.load(fh).get("systems", [])
        else:
            self.os_catalog = []

    def _find_dtb_files(self, boot_root: Path) -> list[Path]:
        if not boot_root.exists():
            return []
        found: list[Path] = []
        if boot_root.is_file() and boot_root.suffix.lower() == ".dtb":
            return [boot_root]

        for p in sorted(boot_root.glob("*.dtb")):
            found.append(p)
        # Check common immediate subdirectories without traversing entire ROM trees
        for sub_name in ("dtb", "dtbs", "boot", "panel", "panels"):
            sub = boot_root / sub_name
            if sub.is_dir():
                for p in sorted(sub.glob("*.dtb")):
                    found.append(p)
        return found

    def analyze_dtb_file(self, dtb_path: Path) -> DtbFileReport:
        md5_hex, sha256_hex = _hash_file(dtb_path)
        size_bytes = dtb_path.stat().st_size
        raw_bytes = dtb_path.read_bytes()
        ascii_blob = _extract_ascii_strings(raw_bytes).lower()

        detected_strings: list[str] = []
        string_family_votes: list[str] = []
        for rule in self.signatures.get("binary_string_heuristics", []):
            needle = rule["needle"].lower()
            if needle in ascii_blob:
                detected_strings.append(rule["label"])
                string_family_votes.append(rule["hardware_family"])

        panel_drivers: list[str] = []
        for token in self.signatures.get("panel_driver_tokens", []):
            if token.lower() in ascii_blob:
                panel_drivers.append(token)

        # 1. Exact MD5 database match
        for entry in self.signatures.get("known_hashes", []):
            if entry.get("md5", "").lower() == md5_hex:
                return DtbFileReport(
                    filename=dtb_path.name,
                    path=str(dtb_path),
                    size_bytes=size_bytes,
                    md5=md5_hex,
                    sha256=sha256_hex,
                    match_type="exact_md5",
                    hardware_family=entry.get("hardware_family", "unknown"),
                    classification=entry.get("classification", "Hardware Identificado"),
                    panel_name=entry.get("panel_name", "Painel Identificado"),
                    detected_strings=detected_strings,
                    panel_drivers=panel_drivers,
                    notes=entry.get("notes", ""),
                    pr_snippet=self._build_pr_snippet(
                        dtb_path.name,
                        md5_hex,
                        sha256_hex,
                        entry.get("hardware_family", "unknown"),
                        entry.get("classification", ""),
                        entry.get("panel_name", ""),
                    ),
                )

        # 2. Filename + binary string heuristics
        lower_name = dtb_path.name.lower()
        for rule in self.signatures.get("filename_heuristics", []):
            if rule["pattern"].lower() == lower_name:
                family = rule.get("hardware_family", "unknown")
                notes = (
                    "MD5 exato ainda não cadastrado na base comunitária; classificado pelo nome do arquivo "
                    "e pelas strings internas da Device Tree."
                )
                return DtbFileReport(
                    filename=dtb_path.name,
                    path=str(dtb_path),
                    size_bytes=size_bytes,
                    md5=md5_hex,
                    sha256=sha256_hex,
                    match_type="heuristic",
                    hardware_family=family,
                    classification=rule.get("classification", "Correspondência por Heurística"),
                    panel_name=rule.get("panel_hint", "Variante de Painel (MD5 não verificado)"),
                    detected_strings=detected_strings,
                    panel_drivers=panel_drivers,
                    notes=notes,
                    pr_snippet=self._build_pr_snippet(
                        dtb_path.name,
                        md5_hex,
                        sha256_hex,
                        family,
                        rule.get("classification", ""),
                        rule.get("panel_hint", ""),
                    ),
                )

        # 3. Binary string fallback even if filename was renamed
        if string_family_votes:
            if "incompatible_fake" in string_family_votes:
                family = "incompatible_fake"
                classification = "Incompatível (Allwinner / GB350)"
            elif "clone_k36" in string_family_votes:
                family = "clone_k36"
                classification = "Clone · K36 / RK3326-EVB"
            else:
                family = "original_r36s"
                classification = "R36S Original"
            return DtbFileReport(
                filename=dtb_path.name,
                path=str(dtb_path),
                size_bytes=size_bytes,
                md5=md5_hex,
                sha256=sha256_hex,
                match_type="heuristic",
                hardware_family=family,
                classification=classification,
                panel_name=", ".join(panel_drivers) if panel_drivers else "DTB Personalizado/Renomeado",
                detected_strings=detected_strings,
                panel_drivers=panel_drivers,
                notes="Classificado a partir das strings FDT internas do binário DTB.",
                pr_snippet=self._build_pr_snippet(
                    dtb_path.name, md5_hex, sha256_hex, family, classification, "TBD"
                ),
            )

        return DtbFileReport(
            filename=dtb_path.name,
            path=str(dtb_path),
            size_bytes=size_bytes,
            md5=md5_hex,
            sha256=sha256_hex,
            match_type="unknown",
            hardware_family="unknown",
            classification="Hardware Desconhecido / DTB não reconhecido",
            panel_name=", ".join(panel_drivers) if panel_drivers else "Painel Não Identificado",
            detected_strings=detected_strings,
            panel_drivers=panel_drivers,
            notes="Envie este hash DTB via Pull Request ou Issue no GitHub para expandir a base do R36Studio.",
            pr_snippet=self._build_pr_snippet(
                dtb_path.name, md5_hex, sha256_hex, "unknown", "Desconhecido", "Painel Desconhecido"
            ),
        )

    @staticmethod
    def _build_pr_snippet(
        filename: str,
        md5_hex: str,
        sha256_hex: str,
        family: str,
        classification: str,
        panel_name: str,
    ) -> dict[str, Any]:
        return {
            "md5": md5_hex,
            "sha256": sha256_hex,
            "filename": filename,
            "hardware_family": family,
            "classification": classification,
            "panel_name": panel_name,
            "confidence": "community_submitted",
            "notes": "Describe your board revision, working OS, and screen behavior here.",
        }

    def analyze_dtb_bytes(self, filename: str, raw_bytes: bytes) -> dict[str, Any]:
        """Analyze an uploaded .dtb binary in isolation (offline PC tester)."""
        import tempfile

        safe_name = Path(filename or "uploaded.dtb").name
        if not safe_name.lower().endswith(".dtb"):
            safe_name = f"{safe_name}.dtb"

        with tempfile.TemporaryDirectory(prefix="r36studio_dtb_") as tmpdir:
            tmp_path = Path(tmpdir) / safe_name
            tmp_path.write_bytes(raw_bytes)
            report = self.analyze_dtb_file(tmp_path)
            report.path = safe_name

        compat = self._build_compatibility_matrix(report.hardware_family)
        return {
            "dtb": report.model_dump(),
            "hardware_family": report.hardware_family,
            "classification": report.classification,
            "panel_summary": report.panel_name,
            "compatibility_matrix": [c.model_dump() for c in compat],
        }

    def analyze_boot_directory(
        self, boot_path: str, volume_label: str = ""
    ) -> HardwareDiagnosticReport:
        root = Path(boot_path)
        partition_hints: list[str] = []
        warnings: list[str] = []

        upper_label = volume_label.strip().upper()
        if upper_label == "EMUELEC":
            partition_hints.append("Rótulo de volume 'EMUELEC' indica fortemente um R36S clone de fábrica.")
        elif upper_label == "BOOT":
            partition_hints.append("Rótulo de volume 'BOOT' detectado (partição de boot padrão ArkOS / clone).")
        elif upper_label in {"ROCKNIX", "AMBERELEC"}:
            partition_hints.append(f"Rótulo de volume '{upper_label}' detectado.")

        if (root / "SYSTEM").exists() and upper_label == "EMUELEC":
            partition_hints.append("Imagem squashfs SYSTEM do EmuELEC encontrada na partição de boot.")
        if (root / "boot.ini").exists():
            partition_hints.append("Arquivo boot.ini presente na partição de boot.")

        dtb_paths = self._find_dtb_files(root)
        dtb_reports = [self.analyze_dtb_file(p) for p in dtb_paths]

        # Determine overall hardware family
        family = "unknown"
        confidence = "low"
        classification = "Dispositivo Não Identificado"
        panel_summary = "Nenhum arquivo DTB encontrado"

        if dtb_reports:
            # Prioritize exact_md5 > heuristic > unknown, and clone indicators if present
            clone_reports = [r for r in dtb_reports if r.hardware_family == "clone_k36"]
            orig_reports = [r for r in dtb_reports if r.hardware_family == "original_r36s"]

            if clone_reports:
                primary = sorted(
                    clone_reports, key=lambda r: 0 if r.match_type == "exact_md5" else 1
                )[0]
                family = "clone_k36"
                classification = primary.classification
                panel_summary = primary.panel_name
                confidence = "high" if primary.match_type == "exact_md5" else "medium"
                warnings.append(
                    "Placa clone detectada! NÃO grave o ArkOS oficial ou AmberELEC padrão — "
                    "isso causará tela preta ou controles invertidos. Use ArkOS4Clone ou ArkOS-K36."
                )
            elif orig_reports:
                primary = sorted(
                    orig_reports, key=lambda r: 0 if r.match_type == "exact_md5" else 1
                )[0]
                family = "original_r36s"
                classification = primary.classification
                panel_summary = primary.panel_name
                confidence = "high" if primary.match_type == "exact_md5" else "medium"
            else:
                panel_summary = dtb_reports[0].panel_name
                warnings.append(
                    "Arquivos DTB foram encontrados, mas nenhum correspondeu a uma assinatura conhecida ainda. "
                    "Sempre faça backup dos seus arquivos .dtb originais antes de gravar um novo sistema."
                )
        else:
            if upper_label == "EMUELEC":
                family = "clone_k36"
                classification = "Provável Clone (Rótulo de Partição EmuELEC)"
                panel_summary = "Nenhum .dtb na raiz"
                confidence = "medium"
                warnings.append("Rótulo de partição EMUELEC detectado sem arquivos .dtb na raiz.")
            else:
                warnings.append("Nenhum arquivo .dtb encontrado na pasta de boot selecionada.")

        compatibility = self._build_compatibility_matrix(family)
        installed_os = self._detect_installed_os(root, upper_label, family)

        return HardwareDiagnosticReport(
            boot_path=str(root),
            hardware_family=family,
            classification=classification,
            panel_summary=panel_summary,
            installed_os=installed_os,
            confidence=confidence,
            partition_hints=partition_hints,
            dtb_files=dtb_reports,
            compatibility_matrix=compatibility,
            warnings=warnings,
        )

    @staticmethod
    def _detect_installed_os(root: Path, upper_label: str, family: str) -> str:
        ext_conf = root / "extlinux" / "extlinux.conf"
        if ext_conf.is_file():
            try:
                text = ext_conf.read_text(encoding="utf-8", errors="ignore")
                for line in text.splitlines():
                    stripped = line.strip()
                    if stripped.upper().startswith("LABEL "):
                        label = stripped[6:].strip()
                        if label:
                            if family == "clone_k36" and "clone" not in label.lower():
                                return f"{label} (Clone)"
                            return label
            except Exception:
                pass
        if upper_label == "EMUELEC":
            return "EmuELEC"
        if upper_label == "ROCKNIX":
            return "ROCKNIX"
        if upper_label == "AMBERELEC":
            return "AmberELEC"
        if (root / "boot.ini").is_file():
            return "ArkOS (Clone)" if family == "clone_k36" else "ArkOS"
        return ""

    @staticmethod
    def get_backups_summary() -> dict[str, Any]:
        bdir = get_backups_dir()
        folders = sorted(
            [p for p in bdir.iterdir() if p.is_dir() and p.name.startswith("boot_backup_")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        items = []
        for f in folders[:10]:
            dt = datetime.fromtimestamp(f.stat().st_mtime)
            items.append(
                {
                    "name": f.name,
                    "path": str(f),
                    "created_display": dt.strftime("%d/%m/%Y %H:%M"),
                    "file_count": sum(1 for x in f.rglob("*") if x.is_file()),
                }
            )
        return {
            "backup_count": len(folders),
            "last_backup": items[0] if items else None,
            "backups": items,
            "backups_dir": str(bdir),
        }

    def _build_compatibility_matrix(self, family: str) -> list[OsCompatibilityItem]:
        items: list[OsCompatibilityItem] = []
        for entry in self.os_catalog:
            targets = entry.get("target_hardware", [])
            raw_status = entry.get("status", "")
            if family == "unknown":
                status = "caution"
                reason = "Hardware ainda não confirmado — verifique seu arquivo DTB antes de gravar."
            elif family in targets:
                if raw_status.startswith("recommended"):
                    status = "recommended"
                    reason = "Melhor opção recomendada para a família da sua placa."
                else:
                    status = "compatible"
                    reason = "Compatível com a família da sua placa detectada."
            else:
                status = "incompatible"
                reason = (
                    "Feito para placas R36S Originais — causará tela preta em clones K36/EmuELEC."
                    if family == "clone_k36"
                    else "Voltado para placas clone K36/EmuELEC e não para o R36S original."
                )

            items.append(
                OsCompatibilityItem(
                    id=entry["id"],
                    name=entry["name"],
                    status=status,
                    summary=entry.get("summary", ""),
                    homepage=entry.get("homepage", ""),
                    profile_id=entry.get("profile_id", "arkos"),
                    reason=reason,
                )
            )
        return items

    def backup_boot_assets(self, boot_path: str) -> dict[str, Any]:
        root = Path(boot_path)
        if not root.exists():
            raise FileNotFoundError(f"Boot path does not exist: {boot_path}")

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_folder = get_backups_dir() / f"boot_backup_{timestamp}"
        backup_folder.mkdir(parents=True, exist_ok=True)

        copied_files: list[str] = []
        # Back up all DTB files, boot.ini, extlinux.conf, and bmp splash files
        patterns = ["*.dtb", "boot.ini", "*.cfg", "*.txt", "config.ini"]
        for pattern in patterns:
            for item in root.glob(pattern):
                if item.is_file():
                    shutil.copy2(item, backup_folder / item.name)
                    copied_files.append(item.name)

        extlinux_dir = root / "extlinux"
        if extlinux_dir.is_dir():
            dest_ext = backup_folder / "extlinux"
            shutil.copytree(extlinux_dir, dest_ext, dirs_exist_ok=True)
            copied_files.append("extlinux/")

        # Also save a diagnostic report manifest inside the backup folder
        report = self.analyze_boot_directory(str(root))
        manifest_path = backup_folder / "diagnostic_manifest.json"
        with manifest_path.open("w", encoding="utf-8") as fh:
            json.dump(report.model_dump(), fh, indent=2)

        return {
            "backup_path": str(backup_folder),
            "files_backed_up": copied_files,
            "file_count": len(copied_files),
            "created_at": timestamp,
        }
