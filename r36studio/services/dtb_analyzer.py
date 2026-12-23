"""DTB (Device Tree Blob) analyzer with FDT binary parsing, ambiguity detection, and modular OS/hardware registries."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from r36studio.models import (
    DtbFileReport,
    HardwareDiagnosticReport,
    OsCompatibilityItem,
)
from r36studio.paths import get_backups_dir, get_database_dir
from r36studio.services.fdt_parser import parse_fdt_bytes
from r36studio.services.os_detectors import detect_boot_os, detect_builtin_selectors

DTB_REF_RE = re.compile(r"([A-Za-z0-9_.-]+\.dtb)", re.IGNORECASE)
UNCONFIRMED_FAMILIES = {"unknown", "ambiguous", "incompatible_fake"}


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


def _extract_bootloader_dtb_refs(boot_root: Path) -> list[str]:
    """Read boot.ini, extlinux/extlinux.conf, and config.ini to identify active boot .dtb filename(s)."""
    refs: list[str] = []
    seen: set[str] = set()
    for rel in ("extlinux/extlinux.conf", "boot.ini", "config.ini"):
        cfg = boot_root / rel
        if not cfg.is_file():
            continue
        try:
            for line in cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                for m in DTB_REF_RE.findall(stripped):
                    low = m.lower()
                    if low not in seen:
                        seen.add(low)
                        refs.append(m)
        except OSError:
            pass
    return refs


class DtbAnalyzer:
    def __init__(self, database_dir: Optional[Path] = None) -> None:
        self.database_dir = database_dir or get_database_dir()
        self.signatures: dict[str, Any] = {}
        self.hardware_families: dict[str, Any] = {}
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
                "panel_init_signatures": [],
                "filename_heuristics": [],
                "binary_string_heuristics": [],
                "panel_driver_tokens": [],
            }

        hw_path = self.database_dir / "hardware_families.json"
        if hw_path.exists():
            with hw_path.open("r", encoding="utf-8") as fh:
                self.hardware_families = json.load(fh).get("families", {})
        else:
            self.hardware_families = {}

        cat_path = self.database_dir / "os_catalog.json"
        if cat_path.exists():
            with cat_path.open("r", encoding="utf-8") as fh:
                self.os_catalog = json.load(fh).get("systems", [])
        else:
            self.os_catalog = []

    def _find_root_dtb_files(self, boot_root: Path) -> list[Path]:
        """Find ONLY root-level .dtb files (never mixes selector subdirs like dtb/clone/ or consoles/)."""
        if not boot_root.exists():
            return []
        if boot_root.is_file() and boot_root.suffix.lower() == ".dtb":
            return [boot_root]
        return sorted(p for p in boot_root.glob("*.dtb") if p.is_file())

    def _family_display(self, family_id: str) -> str:
        meta = self.hardware_families.get(family_id)
        if meta and meta.get("display_name"):
            return str(meta["display_name"])
        fallback = {
            "original_r36s": "R36S Original",
            "r36_variants": "Derivados RK3326 (R36H / R36XX / Plus)",
            "clone_k36": "Clone · K36",
            "soysauce_y3506": "SoySauce · Y3506",
            "clone_g80c": "Clone · G80C/G80CA",
            "incompatible_fake": "Incompatível (Não-RK3326)",
            "ambiguous": "Hardware Ambíguo (Requer Confirmação)",
            "unknown": "Hardware Desconhecido",
        }
        return fallback.get(family_id, family_id)

    def analyze_dtb_file(self, dtb_path: Path, is_active_boot_dtb: bool = True) -> DtbFileReport:
        md5_hex, sha256_hex = _hash_file(dtb_path)
        size_bytes = dtb_path.stat().st_size
        raw_bytes = dtb_path.read_bytes()
        fdt = parse_fdt_bytes(raw_bytes)
        ascii_blob = _extract_ascii_strings(raw_bytes).lower()

        # Combine structured FDT root strings + ASCII strings for rule matching
        fdt_text = " ".join([*fdt["root_compatible"], fdt["root_model"]]).lower()
        searchable_blob = f"{fdt_text}\n{ascii_blob}"

        detected_strings: list[str] = []
        string_family_votes: list[str] = []
        for rule in self.signatures.get("binary_string_heuristics", []):
            needle = rule["needle"].lower()
            if needle in searchable_blob:
                detected_strings.append(rule["label"])
                string_family_votes.append(rule["hardware_family"])

        panel_drivers: list[str] = list(fdt.get("panel_compatibles") or [])
        for token in self.signatures.get("panel_driver_tokens", []):
            if token.lower() in ascii_blob and token not in panel_drivers:
                panel_drivers.append(token)

        pmic_str = ", ".join(fdt.get("pmics") or [])
        panel_init_md5 = str(fdt.get("panel_init_md5") or "")
        common_fdt_kwargs = {
            "panel_init_md5": panel_init_md5,
            "fdt_compatible": fdt.get("root_compatible") or [],
            "fdt_model": fdt.get("root_model") or "",
            "pmic": pmic_str,
            "is_active_boot_dtb": is_active_boot_dtb,
        }

        # 0. Fake / Non-RK3326 hardware ALWAYS wins immediately (safety first!)
        if "incompatible_fake" in string_family_votes:
            return DtbFileReport(
                filename=dtb_path.name,
                path=str(dtb_path),
                size_bytes=size_bytes,
                md5=md5_hex,
                sha256=sha256_hex,
                match_type="heuristic",
                hardware_family="incompatible_fake",
                candidate_families=["incompatible_fake"],
                classification="Incompatível (Não-RK3326: Allwinner / GB350 / S905)",
                panel_name=", ".join(panel_drivers) if panel_drivers else "Chip Não-RK3326",
                detected_strings=detected_strings,
                panel_drivers=panel_drivers,
                notes="Chip não-RK3326 detectado. NÃO grave imagens ArkOS/dArkOS/ROCKNIX/AmberELEC neste aparelho.",
                pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, "incompatible_fake", "Incompatível", "N/A", panel_init_md5),
                **common_fdt_kwargs,
            )

        # 1. Exact MD5 database match (verified)
        for entry in self.signatures.get("known_hashes", []):
            if entry.get("md5", "").lower() == md5_hex:
                fam = entry.get("hardware_family", "unknown")
                return DtbFileReport(
                    filename=dtb_path.name,
                    path=str(dtb_path),
                    size_bytes=size_bytes,
                    md5=md5_hex,
                    sha256=sha256_hex,
                    match_type="exact_md5",
                    hardware_family=fam,
                    candidate_families=[fam],
                    classification=entry.get("classification", self._family_display(fam)),
                    panel_name=entry.get("panel_name", "Painel Identificado"),
                    detected_strings=detected_strings,
                    panel_drivers=panel_drivers,
                    notes=entry.get("notes", ""),
                    pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, fam, entry.get("classification", ""), entry.get("panel_name", ""), panel_init_md5),
                    **common_fdt_kwargs,
                )

        # 2. Structural FDT `panel-init-sequence` MD5 match (verified even when DTB is renamed/recompiled)
        if panel_init_md5:
            for p_entry in self.signatures.get("panel_init_signatures", []):
                if p_entry.get("panel_init_md5", "").lower() == panel_init_md5:
                    fam = p_entry.get("hardware_family", "unknown")
                    return DtbFileReport(
                        filename=dtb_path.name,
                        path=str(dtb_path),
                        size_bytes=size_bytes,
                        md5=md5_hex,
                        sha256=sha256_hex,
                        match_type="fdt_panel_hash",
                        hardware_family=fam,
                        candidate_families=[fam],
                        classification=p_entry.get("classification", self._family_display(fam)),
                        panel_name=p_entry.get("panel_name", "Painel Verificado via FDT"),
                        detected_strings=detected_strings,
                        panel_drivers=panel_drivers,
                        notes=p_entry.get("notes", "Identificado via hash exato de panel-init-sequence no FDT."),
                        pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, fam, p_entry.get("classification", ""), p_entry.get("panel_name", ""), panel_init_md5),
                        **common_fdt_kwargs,
                    )

        unique_string_families = sorted(set(string_family_votes))

        # 3. Filename glob heuristics (explicitly handles ambiguous filenames & filename-vs-FDT conflicts)
        lower_name = dtb_path.name.lower()
        for rule in self.signatures.get("filename_heuristics", []):
            pattern = str(rule.get("pattern") or "").lower()
            if not pattern or not fnmatch.fnmatch(lower_name, pattern):
                continue

            amb_cands = list(rule.get("ambiguous_candidates") or [])
            if amb_cands:
                # Can internal FDT/string votes uniquely disambiguate among candidates?
                narrowed = [f for f in unique_string_families if f in amb_cands]
                if len(narrowed) == 1:
                    fam = narrowed[0]
                    return DtbFileReport(
                        filename=dtb_path.name,
                        path=str(dtb_path),
                        size_bytes=size_bytes,
                        md5=md5_hex,
                        sha256=sha256_hex,
                        match_type="heuristic",
                        hardware_family=fam,
                        candidate_families=[fam],
                        classification=self._family_display(fam),
                        panel_name=rule.get("panel_hint", "Desambiguado via FDT/strings"),
                        detected_strings=detected_strings,
                        panel_drivers=panel_drivers,
                        notes="Nome de arquivo ambíguo, mas desambiguado pelas strings FDT internas.",
                        pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, fam, self._family_display(fam), rule.get("panel_hint", ""), panel_init_md5),
                        **common_fdt_kwargs,
                    )
                cands_all = sorted(set(amb_cands) | set(unique_string_families))
                return DtbFileReport(
                    filename=dtb_path.name,
                    path=str(dtb_path),
                    size_bytes=size_bytes,
                    md5=md5_hex,
                    sha256=sha256_hex,
                    match_type="ambiguous",
                    hardware_family="ambiguous",
                    candidate_families=cands_all,
                    classification=rule.get("classification", "DTB Ambíguo"),
                    panel_name=rule.get("panel_hint", "Requer confirmação de hardware"),
                    detected_strings=detected_strings,
                    panel_drivers=panel_drivers,
                    notes=(
                        f"Nome '{dtb_path.name}' é usado por múltiplas famílias ({', '.join(cands_all)}) "
                        "e o MD5/panel-init-sequence não está cadastrado. Ações automáticas de boot/DTB ficam bloqueadas."
                    ),
                    pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, "ambiguous", "Ambíguo", rule.get("panel_hint", ""), panel_init_md5),
                    **common_fdt_kwargs,
                )

            fam = str(rule.get("hardware_family") or "unknown")
            # Detect conflict: e.g., SoySauce or G80C DTB renamed to rk3326-r35s-linux.dtb
            conflicting = [f for f in unique_string_families if f != fam]
            if conflicting and fam not in unique_string_families:
                cands_conflict = sorted({fam, *conflicting})
                return DtbFileReport(
                    filename=dtb_path.name,
                    path=str(dtb_path),
                    size_bytes=size_bytes,
                    md5=md5_hex,
                    sha256=sha256_hex,
                    match_type="ambiguous",
                    hardware_family="ambiguous",
                    candidate_families=cands_conflict,
                    classification=f"Conflito Nome vs FDT ({', '.join(cands_conflict)})",
                    panel_name=", ".join(panel_drivers) if panel_drivers else rule.get("panel_hint", "Conflito DTB"),
                    detected_strings=detected_strings,
                    panel_drivers=panel_drivers,
                    notes=(
                        f"O nome '{dtb_path.name}' sugere '{fam}', mas o conteúdo interno indica {conflicting}. "
                        "Marcado como ambíguo por segurança."
                    ),
                    pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, "ambiguous", "Conflito", rule.get("panel_hint", ""), panel_init_md5),
                    **common_fdt_kwargs,
                )

            return DtbFileReport(
                filename=dtb_path.name,
                path=str(dtb_path),
                size_bytes=size_bytes,
                md5=md5_hex,
                sha256=sha256_hex,
                match_type="heuristic",
                hardware_family=fam,
                candidate_families=[fam],
                classification=rule.get("classification", self._family_display(fam)),
                panel_name=rule.get("panel_hint", "Variante de Painel (MD5 não verificado)"),
                detected_strings=detected_strings,
                panel_drivers=panel_drivers,
                notes="MD5 exato ainda não cadastrado na base comunitária; classificado pelo padrão do arquivo e FDT.",
                pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, fam, rule.get("classification", ""), rule.get("panel_hint", ""), panel_init_md5),
                **common_fdt_kwargs,
            )

        # 4. Binary string / FDT compatible fallback (never silences multi-family conflicts)
        if len(unique_string_families) == 1:
            fam = unique_string_families[0]
            cls = self._family_display(fam)
            return DtbFileReport(
                filename=dtb_path.name,
                path=str(dtb_path),
                size_bytes=size_bytes,
                md5=md5_hex,
                sha256=sha256_hex,
                match_type="heuristic",
                hardware_family=fam,
                candidate_families=[fam],
                classification=cls,
                panel_name=", ".join(panel_drivers) if panel_drivers else "DTB Personalizado/Renomeado",
                detected_strings=detected_strings,
                panel_drivers=panel_drivers,
                notes="Classificado a partir das strings FDT internas do binário DTB.",
                pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, fam, cls, "TBD", panel_init_md5),
                **common_fdt_kwargs,
            )

        if len(unique_string_families) > 1:
            return DtbFileReport(
                filename=dtb_path.name,
                path=str(dtb_path),
                size_bytes=size_bytes,
                md5=md5_hex,
                sha256=sha256_hex,
                match_type="ambiguous",
                hardware_family="ambiguous",
                candidate_families=unique_string_families,
                classification=f"Hardware Ambíguo ({', '.join(unique_string_families)})",
                panel_name=", ".join(panel_drivers) if panel_drivers else "Múltiplas assinaturas FDT",
                detected_strings=detected_strings,
                panel_drivers=panel_drivers,
                notes="Múltiplas famílias candidatas encontradas no DTB; confirmação manual necessária.",
                pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, "ambiguous", "Ambíguo", "TBD", panel_init_md5),
                **common_fdt_kwargs,
            )

        # 5. Unknown fallback — still exposes real FDT structural telemetry (compatible, PMIC, panel-init MD5)
        return DtbFileReport(
            filename=dtb_path.name,
            path=str(dtb_path),
            size_bytes=size_bytes,
            md5=md5_hex,
            sha256=sha256_hex,
            match_type="unknown",
            hardware_family="unknown",
            candidate_families=[],
            classification="Hardware Desconhecido / DTB não reconhecido",
            panel_name=", ".join(panel_drivers) if panel_drivers else (f"FDT panel MD5 {panel_init_md5[:10]}" if panel_init_md5 else "Painel Não Identificado"),
            detected_strings=detected_strings,
            panel_drivers=panel_drivers,
            notes="Envie este hash DTB (e panel_init_md5) via Issue/PR para expandir a base comunitária do R36Studio.",
            pr_snippet=self._build_pr_snippet(dtb_path.name, md5_hex, sha256_hex, "unknown", "Desconhecido", "Painel Desconhecido", panel_init_md5),
            **common_fdt_kwargs,
        )

    @staticmethod
    def _build_pr_snippet(
        filename: str,
        md5_hex: str,
        sha256_hex: str,
        family: str,
        classification: str,
        panel_name: str,
        panel_init_md5: str = "",
    ) -> dict[str, Any]:
        return {
            "md5": md5_hex,
            "sha256": sha256_hex,
            "panel_init_md5": panel_init_md5,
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
            "candidate_families": report.candidate_families,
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
            partition_hints.append("Rótulo de volume 'EMUELEC' indica imagem de clone de fábrica (K36 / G80C / SoySauce).")
        elif upper_label == "BOOT":
            partition_hints.append("Rótulo de volume 'BOOT' detectado (partição de boot padrão ArkOS / dArkOS / clone).")
        elif upper_label in {"ROCKNIX", "AMBERELEC", "PAN4ELEC", "DARKOS"}:
            partition_hints.append(f"Rótulo de volume '{upper_label}' detectado.")

        if (root / "SYSTEM").exists() and upper_label == "EMUELEC":
            partition_hints.append("Imagem squashfs SYSTEM do EmuELEC encontrada na partição de boot.")
        if (root / "boot.ini").exists():
            partition_hints.append("Arquivo boot.ini presente na partição de boot.")

        builtin_selectors = detect_builtin_selectors(root)
        active_refs = {r.lower() for r in _extract_bootloader_dtb_refs(root)}
        root_dtbs = self._find_root_dtb_files(root)

        # Prioritize ONLY the DTB(s) actively referenced by the bootloader; never let selector folders hijack detection!
        active_dtbs = [p for p in root_dtbs if p.name.lower() in active_refs] if active_refs else []
        if active_dtbs:
            selected_paths = active_dtbs
            evidence_source = "active_bootloader_dtb"
        elif len(root_dtbs) == 1:
            selected_paths = root_dtbs
            evidence_source = "single_root_dtb"
        elif len(root_dtbs) > 1:
            selected_paths = root_dtbs
            evidence_source = "multi_root_dtb"
        elif builtin_selectors:
            selected_paths = []
            evidence_source = "multi_board_unconfigured"
        else:
            selected_paths = []
            evidence_source = "no_dtb"

        dtb_reports = [self.analyze_dtb_file(p, is_active_boot_dtb=True) for p in selected_paths]

        family = "unknown"
        candidate_families: list[str] = []
        confidence = "low"
        confidence_level = "unknown"
        classification = "Dispositivo Não Identificado"
        panel_summary = "Nenhum arquivo DTB ativo encontrado"

        if dtb_reports:
            fams_found = {r.hardware_family for r in dtb_reports}
            if "incompatible_fake" in fams_found:
                primary = next(r for r in dtb_reports if r.hardware_family == "incompatible_fake")
                family = "incompatible_fake"
                candidate_families = ["incompatible_fake"]
                classification = primary.classification
                panel_summary = primary.panel_name
                confidence = "high"
                confidence_level = "verified"
                warnings.append(
                    "Chip não-RK3326 detectado! NÃO grave ArkOS, dArkOS, ROCKNIX ou AmberELEC neste cartão."
                )
            else:
                concrete_reports = [r for r in dtb_reports if r.hardware_family not in UNCONFIRMED_FAMILIES]
                concrete_fams = sorted({r.hardware_family for r in concrete_reports})
                ambiguous_reports = [r for r in dtb_reports if r.hardware_family == "ambiguous"]

                if len(concrete_fams) == 1 and not ambiguous_reports:
                    primary = sorted(
                        concrete_reports,
                        key=lambda r: 0 if r.match_type in {"exact_md5", "fdt_panel_hash"} else 1,
                    )[0]
                    family = primary.hardware_family
                    candidate_families = [family]
                    classification = primary.classification
                    panel_summary = primary.panel_name
                    is_verified = primary.match_type in {"exact_md5", "fdt_panel_hash"}
                    confidence = "high" if is_verified else "medium"
                    confidence_level = "verified" if is_verified else "probable"
                    if family in {"clone_k36", "soysauce_y3506", "clone_g80c"}:
                        warnings.append(
                            f"Placa {self._family_display(family)} detectada pelo DTB no SD! "
                            "NÃO grave o ArkOS oficial de R36S Original — isso causará tela preta."
                        )
                elif len(concrete_fams) > 1 or ambiguous_reports:
                    cands: set[str] = set(concrete_fams)
                    for ar in ambiguous_reports:
                        cands.update(ar.candidate_families)
                    family = "ambiguous"
                    candidate_families = sorted(cands)
                    classification = f"Hardware Ambíguo ({', '.join(candidate_families)})"
                    panel_summary = dtb_reports[0].panel_name
                    confidence = "low"
                    confidence_level = "ambiguous"
                    warnings.append(
                        "O arquivo DTB na partição BOOT corresponde a múltiplas famílias candidatas "
                        f"({', '.join(candidate_families)}). O R36Studio permite leitura e backup, mas "
                        "bloqueia ações automáticas de Boot/DTB até confirmação."
                    )
                else:
                    panel_summary = dtb_reports[0].panel_name
                    warnings.append(
                        "Arquivos DTB foram encontrados, mas nenhum correspondeu a uma assinatura conhecida ainda. "
                        "Sempre faça backup dos seus arquivos .dtb originais antes de gravar um novo sistema."
                    )
        else:
            if evidence_source == "multi_board_unconfigured":
                panel_summary = f"Imagem multi-placa sem DTB selecionado ({', '.join(builtin_selectors)})"
                warnings.append(
                    "Esta imagem possui seletor próprio de placas/telas e ainda não tem um DTB ativo na raiz. "
                    "Use o seletor da própria imagem antes do 1º boot."
                )
            elif upper_label == "EMUELEC":
                family = "ambiguous"
                candidate_families = ["clone_k36", "clone_g80c", "soysauce_y3506"]
                classification = "Provável Clone (Rótulo EmuELEC — subfamília não confirmada)"
                panel_summary = "Nenhum .dtb na raiz"
                confidence = "low"
                confidence_level = "ambiguous"
                evidence_source = "volume_label_only"
                warnings.append(
                    "Rótulo EMUELEC detectado sem .dtb na raiz: pode ser K36, G80C ou SoySauce. "
                    "Ações destrutivas/injeção de DTB ficam bloqueadas até identificação confiável."
                )
            else:
                warnings.append("Nenhum arquivo .dtb encontrado na raiz da pasta de boot selecionada.")

        # Remind transparently that DTB reflects what is flashed on SD, not physically probed over USB
        if dtb_reports and family not in {"unknown", "incompatible_fake"}:
            partition_hints.append(
                "Nota: identificação baseada no DTB gravado neste cartão SD (confirme se este sistema dava vídeo no seu aparelho)."
            )

        os_info = detect_boot_os(root, volume_label=volume_label, hardware_family=family)
        destructive_allowed = confidence_level == "verified" and family not in UNCONFIRMED_FAMILIES
        compatibility = self._build_compatibility_matrix(family)

        return HardwareDiagnosticReport(
            boot_path=str(root),
            hardware_family=family,
            candidate_families=candidate_families,
            classification=classification,
            panel_summary=panel_summary,
            installed_os=os_info["display_name"],
            detected_os_family=os_info["os_family"],
            confidence=confidence,
            confidence_level=confidence_level,
            evidence_source=evidence_source,
            destructive_actions_allowed=destructive_allowed,
            builtin_selectors=os_info["builtin_selectors"],
            partition_hints=partition_hints,
            dtb_files=dtb_reports,
            compatibility_matrix=compatibility,
            warnings=warnings,
        )

    @staticmethod
    def _detect_installed_os(root: Path, upper_label: str, family: str) -> str:
        return str(detect_boot_os(root, volume_label=upper_label, hardware_family=family).get("display_name") or "")

    @staticmethod
    def _parse_created_ts(raw_created_at: Any, fallback_ts: float) -> float:
        if isinstance(raw_created_at, (int, float)) and raw_created_at > 0:
            return float(raw_created_at)
        if isinstance(raw_created_at, str) and raw_created_at.strip():
            text = raw_created_at.strip()
            try:
                return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
            for fmt in ("%Y%m%d_%H%M%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S"):
                try:
                    return datetime.strptime(text, fmt).timestamp()
                except ValueError:
                    continue
        return fallback_ts

    @staticmethod
    def _format_modules_summary(modules: Any, consoles: Any) -> str:
        labels: list[str] = []
        mod_list = [str(m).strip().lower() for m in modules] if isinstance(modules, list) else []
        has_consoles = isinstance(consoles, list) and len(consoles) > 0

        def _add(lbl: str) -> None:
            if lbl not in labels:
                labels.append(lbl)

        if "roms" in mod_list or "games" in mod_list or has_consoles:
            _add("Jogos")
        if "saves" in mod_list:
            _add("Saves")
        if "bios" in mod_list:
            _add("BIOS")
        if "dtb" in mod_list or "boot" in mod_list:
            _add("Boot/DTB")
        if "ports" in mod_list or "portmaster" in mod_list:
            _add("PortMaster")
        if "themes" in mod_list or "temas" in mod_list:
            _add("Temas")

        if not labels:
            return ""
        if len(labels) == 1:
            return labels[0]
        if len(labels) == 2:
            return f"{labels[0]} e {labels[1]}"
        return f"{', '.join(labels[:-1])} e {labels[-1]}"

    @staticmethod
    def _shallow_folder_stats(folder: Path) -> tuple[int, int]:
        """Count files and bytes only at root and 1-level subdirs (fast for small boot_backup_*)."""
        file_count = 0
        size_bytes = 0
        try:
            for entry in folder.iterdir():
                try:
                    if entry.is_file():
                        file_count += 1
                        size_bytes += entry.stat().st_size
                    elif entry.is_dir():
                        for sub in entry.iterdir():
                            try:
                                if sub.is_file():
                                    file_count += 1
                                    size_bytes += sub.stat().st_size
                            except OSError:
                                continue
                except OSError:
                    continue
        except OSError:
            pass
        return file_count, size_bytes

    @classmethod
    def _build_modular_entry_from_manifest(
        cls,
        *,
        name: str,
        path: Path,
        fallback_ts: float,
        manifest: Optional[dict[str, Any]],
        in_progress_marker: bool = False,
        override_size_bytes: Optional[int] = None,
    ) -> dict[str, Any]:
        if isinstance(manifest, dict):
            failed_files = manifest.get("failed_files")
            incomplete = (
                (manifest.get("complete") is False)
                or in_progress_marker
                or (isinstance(failed_files, list) and len(failed_files) > 0)
            )
            modules_summary = cls._format_modules_summary(
                manifest.get("modules"), manifest.get("consoles")
            )
            if incomplete:
                origin_label = (
                    f"Backup modular · {modules_summary} (incompleto)"
                    if modules_summary
                    else "Backup modular (incompleto)"
                )
            else:
                origin_label = f"Backup modular · {modules_summary}" if modules_summary else "Backup modular"

            try:
                raw_size = int(manifest.get("total_bytes") or 0)
            except (TypeError, ValueError):
                raw_size = 0
            try:
                raw_files = int(manifest.get("total_files") or 0)
            except (TypeError, ValueError):
                raw_files = 0

            size_bytes = override_size_bytes if override_size_bytes is not None else max(0, raw_size)
            file_count = max(0, raw_files)
            created_ts = cls._parse_created_ts(manifest.get("created_at"), fallback_ts)
        else:
            incomplete = True
            modules_summary = ""
            origin_label = "Backup modular (incompleto)"
            size_bytes = override_size_bytes if override_size_bytes is not None else 0
            file_count = 0
            created_ts = fallback_ts

        dt = datetime.fromtimestamp(created_ts)
        return {
            "name": name,
            "path": str(path),
            "created_display": dt.strftime("%d/%m/%Y %H:%M"),
            "created_ts": float(created_ts),
            "file_count": int(file_count),
            "size_bytes": int(size_bytes),
            "source_type": "modular",
            "origin_label": origin_label,
            "modules_summary": modules_summary,
            "incomplete_backup": bool(incomplete),
        }

    @classmethod
    def get_backups_summary(cls) -> dict[str, Any]:
        bdir = get_backups_dir()
        if not bdir.exists() or not bdir.is_dir():
            return {
                "backup_count": 0,
                "last_backup": None,
                "backups": [],
                "backups_dir": str(bdir),
            }

        manifest_names = ("backup_manifest.json", "r36studio_backup.json")
        entries: list[dict[str, Any]] = []
        final_zip_names: set[str] = set()
        part_zip_paths: list[Path] = []

        try:
            root_children = list(bdir.iterdir())
        except OSError:
            root_children = []

        for child in root_children:
            try:
                st = child.stat()
            except OSError:
                continue

            if child.is_dir():
                if child.name.startswith("boot_backup_"):
                    file_count, size_bytes = cls._shallow_folder_stats(child)
                    created_ts = float(st.st_mtime)
                    dt = datetime.fromtimestamp(created_ts)
                    entries.append(
                        {
                            "name": child.name,
                            "path": str(child),
                            "created_display": dt.strftime("%d/%m/%Y %H:%M"),
                            "created_ts": created_ts,
                            "file_count": file_count,
                            "size_bytes": size_bytes,
                            "source_type": "boot_dtb",
                            "origin_label": "Backup de Boot e DTB",
                            "modules_summary": "Boot e DTB",
                            "incomplete_backup": False,
                        }
                    )
                    continue

                in_progress = (child / ".backup_in_progress").exists()
                manifest_file = next((child / m for m in manifest_names if (child / m).is_file()), None)
                is_modular_folder = (
                    manifest_file is not None
                    or in_progress
                    or child.name.startswith("R36S_Backup_")
                )
                if not is_modular_folder:
                    continue

                manifest_data: Optional[dict[str, Any]] = None
                if manifest_file is not None:
                    try:
                        parsed = json.loads(manifest_file.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict):
                            manifest_data = parsed
                    except (OSError, ValueError, TypeError):
                        manifest_data = None

                entries.append(
                    cls._build_modular_entry_from_manifest(
                        name=child.name,
                        path=child,
                        fallback_ts=float(st.st_mtime),
                        manifest=manifest_data,
                        in_progress_marker=in_progress,
                    )
                )
                continue

            if child.is_file():
                low_name = child.name.lower()
                if low_name.endswith(".zip.part"):
                    part_zip_paths.append(child)
                    continue
                if not low_name.endswith(".zip"):
                    continue

                final_zip_names.add(low_name)
                manifest_data = None
                try:
                    with zipfile.ZipFile(child, "r") as zf:
                        names_in_zip = set(zf.namelist())
                        m_name = next((m for m in manifest_names if m in names_in_zip), None)
                        if m_name:
                            parsed = json.loads(zf.read(m_name).decode("utf-8"))
                            if isinstance(parsed, dict):
                                manifest_data = parsed
                except (OSError, zipfile.BadZipFile, KeyError, ValueError, TypeError):
                    manifest_data = None

                entries.append(
                    cls._build_modular_entry_from_manifest(
                        name=child.name,
                        path=child,
                        fallback_ts=float(st.st_mtime),
                        manifest=manifest_data,
                        in_progress_marker=False,
                        override_size_bytes=int(st.st_size),
                    )
                )

        # Include orphan .zip.part only if no completed backups exist and no final .zip matches
        if not entries and part_zip_paths:
            for p_part in part_zip_paths:
                final_candidate = p_part.name[:-5].lower()
                if final_candidate in final_zip_names:
                    continue
                try:
                    st = p_part.stat()
                except OSError:
                    continue
                entries.append(
                    cls._build_modular_entry_from_manifest(
                        name=p_part.name,
                        path=p_part,
                        fallback_ts=float(st.st_mtime),
                        manifest=None,
                        in_progress_marker=True,
                        override_size_bytes=int(st.st_size),
                    )
                )

        entries.sort(key=lambda item: item["created_ts"], reverse=True)
        limited = entries[:15]
        return {
            "backup_count": len(entries),
            "last_backup": limited[0] if limited else None,
            "backups": limited,
            "backups_dir": str(bdir),
        }

    def _build_compatibility_matrix(self, family: str) -> list[OsCompatibilityItem]:
        items: list[OsCompatibilityItem] = []
        fam_meta = self.hardware_families.get(family) or {}

        for entry in self.os_catalog:
            targets = entry.get("target_hardware", [])
            raw_status = entry.get("status", "")
            maint = entry.get("maintenance_status", "active")

            if family == "incompatible_fake":
                status = "incompatible"
                reason = fam_meta.get(
                    "incompatible_reason",
                    "Chip não-RK3326 detectado — nenhuma imagem RK3326 é compatível.",
                )
            elif family in {"unknown", "ambiguous"}:
                status = "caution"
                reason = (
                    "Hardware ambíguo ou ainda não confirmado — confirme seu DTB antes de escolher/gravar uma ISO."
                )
            elif family in targets:
                if raw_status.startswith("recommended") and maint == "active":
                    status = "recommended"
                    reason = f"Melhor opção ativa recomendada para {self._family_display(family)}."
                elif maint in {"archived", "legacy"}:
                    status = "compatible"
                    reason = "Compatível, mas arquivado/legado — prefira uma build ativamente mantida."
                else:
                    status = "compatible"
                    reason = f"Compatível com {self._family_display(family)}."
            else:
                status = "incompatible"
                reason = fam_meta.get(
                    "incompatible_reason",
                    "Não compatível com a família de hardware detectada.",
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
