"""Compile offline bilingual EN/FR synonyms dictionary into assets/dictionaries/synonyms_en_fr.json.gz.

Supports both official LibreOffice MyThes v2 ``.dat`` files (``--en-dat``, ``--fr-dat``)
and the built-in offline bilingual MSP seed overlay.
"""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import sys
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OVERLAY_PATH = ROOT_DIR / "assets" / "dictionaries" / "synonyms_msp_overlay.json"
DEFAULT_OUTPUT_PATH = ROOT_DIR / "assets" / "dictionaries" / "synonyms_en_fr.json.gz"

_BUILTIN_SEED: dict[str, dict[str, list[str]]] = {
    "en": {
        "access": ["permission", "entry", "login", "authorization"],
        "account": ["profile", "identity", "user", "login"],
        "alert": ["warning", "notification", "notice", "alarm"],
        "backup": ["snapshot", "archive", "copy", "restore point"],
        "blocked": ["denied", "prevented", "restricted", "stopped"],
        "clear": ["purge", "flush", "wipe", "remove"],
        "connect": ["attach", "link", "join", "reach"],
        "copy": ["duplicate", "clone", "replicate", "backup"],
        "crash": ["hang", "freeze", "halt", "failure"],
        "delete": ["remove", "erase", "purge", "discard"],
        "device": ["endpoint", "machine", "hardware", "station"],
        "disconnect": ["detach", "drop", "terminate", "unlink"],
        "fast": ["quick", "rapid", "responsive", "prompt"],
        "help": ["assist", "support", "guide", "aid"],
        "impact": ["effect", "scope", "severity", "blast radius"],
        "install": ["deploy", "setup", "add", "provision"],
        "log": ["record", "trace", "event", "entry"],
        "missing": ["absent", "unavailable", "lost", "omitted"],
        "monitor": ["watch", "track", "observe", "audit"],
        "notify": ["inform", "alert", "advise", "update"],
        "password": ["credential", "passcode", "secret", "passphrase"],
        "queue": ["backlog", "spool", "pending list", "buffer"],
        "reset": ["reinitialize", "restore", "clear", "rebuild"],
        "retry": ["reattempt", "rerun", "repeat", "recheck"],
        "service": ["daemon", "process", "component", "module"],
        "status": ["state", "condition", "health", "stage"],
        "stop": ["halt", "terminate", "pause", "kill"],
        "sync": ["synchronize", "replicate", "refresh", "align"],
        "timeout": ["expiration", "delay", "hang", "stall"],
        "user": ["operator", "account", "end-user", "requester"],
        "warning": ["caution", "alert", "notice", "advisory"],
    },
    "fr": {
        "ajouter": ["insérer", "inclure", "joindre", "intégrer"],
        "alerte": ["avertissement", "notification", "avis", "signal"],
        "bloqué": ["refusé", "interdit", "restreint", "interrompu"],
        "compte": ["profil", "identifiant", "utilisateur", "accès"],
        "connexion": ["liaison", "branchement", "accès", "session"],
        "corriger": ["réparer", "régler", "résoudre", "ajuster"],
        "demande": ["requête", "billet", "ticket", "sollicitation"],
        "effacer": ["supprimer", "vider", "purger", "nettoyer"],
        "échec": ["erreur", "panne", "défaillance", "anomalie"],
        "envoyer": ["transmettre", "acheminer", "expédier", "diffuser"],
        "installer": ["déployer", "configurer", "ajouter", "mettre en place"],
        "journal": ["trace", "enregistrement", "événement", "historique"],
        "lancer": ["exécuter", "démarrer", "initier", "activer"],
        "lien": ["connexion", "raccordement", "accès", "URL"],
        "manquant": ["absent", "introuvable", "indisponible", "perdu"],
        "mettre": ["placer", "configurer", "appliquer", "définir"],
        "mot": ["terme", "expression", "vocable", "clef"],
        "modifier": ["changer", "ajuster", "adapter", "mettre à jour"],
        "nettoyer": ["vider", "purger", "effacer", "assainir"],
        "notification": ["alerte", "avis", "message", "rappel"],
        "ouvrir": ["lancer", "afficher", "accéder", "exécuter"],
        "rapide": ["bref", "prompt", "véloce", "immédiat"],
        "rétablir": ["restaurer", "réparer", "réactiver", "relancer"],
        "rechercher": ["chercher", "trouver", "repérer", "filtrer"],
        "réinitialiser": ["remettre à zéro", "restaurer", "réparer", "vider"],
        "statut": ["état", "situation", "santé", "phase"],
        "supprimer": ["effacer", "retirer", "éliminer", "enlever"],
        "tester": ["essayer", "vérifier", "valider", "contrôler"],
        "utilisateur": ["opérateur", "client", "usager", "demandeur"],
        "vider": ["purger", "nettoyer", "effacer", "libérer"],
    },
}


def parse_mythes_dat(dat_path: Path) -> dict[str, list[str]]:
    """Parse a LibreOffice MyThes v2 ``.dat`` file into {lowercase_word: [synonyms]}."""
    raw_bytes = dat_path.read_bytes()
    first_nl = raw_bytes.find(b"\n")
    if first_nl < 0:
        return {}
    encoding_name = raw_bytes[:first_nl].decode("ascii", errors="ignore").strip() or "utf-8"
    try:
        text = raw_bytes[first_nl + 1 :].decode(encoding_name, errors="replace")
    except LookupError:
        text = raw_bytes[first_nl + 1 :].decode("utf-8", errors="replace")

    lines = text.splitlines()
    entries: dict[str, list[str]] = {}
    idx = 0
    total = len(lines)
    while idx < total:
        header = lines[idx].strip()
        idx += 1
        if not header or "|" not in header:
            continue
        parts = header.split("|", 1)
        headword = parts[0].strip().lower()
        try:
            sense_count = int(parts[1].strip())
        except ValueError:
            continue
        if sense_count <= 0:
            continue

        syns: list[str] = []
        seen: set[str] = {headword}
        for _ in range(sense_count):
            if idx >= total:
                break
            sense_line = lines[idx].strip()
            idx += 1
            if not sense_line:
                continue
            tokens = sense_line.split("|")
            # First token in MyThes v2 is part-of-speech tag like "(noun)" or "(adj)"
            start_pos = 1 if tokens and tokens[0].startswith("(") else 0
            for raw_syn in tokens[start_pos:]:
                cand = raw_syn.strip()
                if not cand:
                    continue
                # Strip trailing parenthetical annotations like "(generic term)"
                paren = cand.find(" (")
                if paren > 0:
                    cand = cand[:paren].strip()
                key = cand.lower()
                if cand and key not in seen:
                    seen.add(key)
                    syns.append(cand)
        if headword and syns:
            existing = entries.get(headword)
            if existing is None:
                entries[headword] = syns
            else:
                ex_seen = {w.lower() for w in existing}
                for cand in syns:
                    if cand.lower() not in ex_seen:
                        existing.append(cand)
                        ex_seen.add(cand.lower())
    return entries


def _merge_synonym_table(
    target: dict[str, list[str]],
    source: dict[str, list[str]],
    *,
    prioritize: bool = False,
) -> None:
    for raw_word, raw_syns in source.items():
        key = raw_word.strip().lower()
        if not key:
            continue
        cleaned: list[str] = []
        seen: set[str] = {key}
        for syn in raw_syns:
            s = str(syn).strip()
            if s and s.lower() not in seen:
                seen.add(s.lower())
                cleaned.append(s)
        if not cleaned:
            continue
        if key not in target:
            target[key] = cleaned
            continue
        if prioritize:
            merged = list(cleaned)
            m_seen = {w.lower() for w in merged}
            for w in target[key]:
                if w.lower() not in m_seen:
                    merged.append(w)
                    m_seen.add(w.lower())
            target[key] = merged
        else:
            existing = target[key]
            ex_seen = {w.lower() for w in existing}
            for w in cleaned:
                if w.lower() not in ex_seen:
                    existing.append(w)
                    ex_seen.add(w.lower())


def build_dictionary(
    *,
    en_dat: Path | None = None,
    fr_dat: Path | None = None,
    overlay_path: Path | None = DEFAULT_OVERLAY_PATH,
    output_path: Path = DEFAULT_OUTPUT_PATH,
) -> dict[str, Any]:
    """Build and write gzipped EN/FR synonyms JSON dictionary."""
    data: dict[str, dict[str, list[str]]] = {"en": {}, "fr": {}}
    _merge_synonym_table(data["en"], _BUILTIN_SEED["en"])
    _merge_synonym_table(data["fr"], _BUILTIN_SEED["fr"])

    if en_dat is not None and en_dat.is_file():
        _merge_synonym_table(data["en"], parse_mythes_dat(en_dat))
    if fr_dat is not None and fr_dat.is_file():
        _merge_synonym_table(data["fr"], parse_mythes_dat(fr_dat))

    if overlay_path is not None and overlay_path.is_file():
        overlay_raw = json.loads(overlay_path.read_text(encoding="utf-8"))
        for lang in ("en", "fr"):
            lang_map = overlay_raw.get(lang)
            if isinstance(lang_map, dict):
                _merge_synonym_table(data[lang], lang_map, prioritize=True)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "en": dict(sorted(data["en"].items())),
        "fr": dict(sorted(data["fr"].items())),
    }
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with gzip.open(output_path, "wb", compresslevel=9) as gz:
        gz.write(raw_json)
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compile offline bilingual EN/FR synonyms dictionary for GuideIT Master."
    )
    parser.add_argument("--en-dat", type=Path, default=None, help="Optional English MyThes v2 .dat file")
    parser.add_argument("--fr-dat", type=Path, default=None, help="Optional French MyThes v2 .dat file")
    parser.add_argument(
        "--overlay",
        type=Path,
        default=DEFAULT_OVERLAY_PATH,
        help="Curated MSP overlay JSON path",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Output .json.gz path",
    )
    args = parser.parse_args(argv)

    payload = build_dictionary(
        en_dat=args.en_dat,
        fr_dat=args.fr_dat,
        overlay_path=args.overlay,
        output_path=args.output,
    )
    print(
        f"Compiled synonyms dictionary: EN={len(payload['en'])} headword(s), "
        f"FR={len(payload['fr'])} headword(s) -> {args.output}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
