#!/usr/bin/env python3
"""
camt2hledger/app.py — Flask web interface for CAMT.053 transaction categorization.

Application factory pattern: call create_app(data_dir, config_dir) to get a configured Flask app.
"""

from __future__ import annotations

import csv
import glob
import hashlib
import io
import json
import os
import re
import tempfile
from collections import Counter

from flask import Flask, Response, jsonify, render_template, request

from camt2hledger.convert import (
    Balance,
    Transaction,
    clean_desc,
    fmt_amount,
    parse_camt,
    parse_camt_balances,
    parse_rules,
)

# ---------------------------------------------------------------------------
# Module-level globals — set by create_app(), used by route functions
# ---------------------------------------------------------------------------
RULES_PATH: str = ""
OVERRIDES_PATH: str = ""
JOURNAL_PATH: str = ""
ACCOUNTS_PATH: str = ""
XML_DIR: str = ""
YEAR: str = ""

DEFAULT_ACCOUNT = "te-categoriseren"

# In-memory state
transactions: list[Transaction] = []
tx_by_id: dict[str, Transaction] = {}
balances: list[Balance] = []
rules_default: str = DEFAULT_ACCOUNT
rules_list: list[tuple[re.Pattern, str]] = []
rules_raw: list[dict] = []  # [{pattern_str, account, comment}, ...]
overrides: dict[str, str] = {}
accounts: list[str] = []


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def tx_id(tx: Transaction) -> str:
    """Stable, deterministic transaction ID based on bank reference.
    Uses own_iban + AcctSvcrRef — fields that never change with parser updates.
    Fallback for entries without AcctSvcrRef (rente, kosten): date + amount + direction."""
    if tx.bank_ref:
        key = f"{tx.own_iban}|{tx.bank_ref}"
    else:
        key = f"{tx.own_iban}|{tx.date}|{tx.amount:.2f}|{tx.direction}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


def effective_category(tx: Transaction) -> tuple[str, str]:
    """Return (account, source) where source is 'override', 'rule', or 'default'."""
    tid = tx_id(tx)
    if tid in overrides:
        return overrides[tid], "override"
    # Match using rules_raw (supports own_iban filter)
    for rule in rules_raw:
        if match_pattern(tx, rule["pattern_str"], rule.get("own_iban", "")):
            return rule["account"], "rule"
    return DEFAULT_ACCOUNT, "default"


def load_overrides() -> dict[str, str]:
    if os.path.exists(OVERRIDES_PATH):
        with open(OVERRIDES_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_overrides(data: dict[str, str]) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(OVERRIDES_PATH), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, OVERRIDES_PATH)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def parse_rules_raw(path: str) -> list[dict]:
    """Parse rules file into list of dicts with pattern_str, account, comment."""
    result = []
    if not os.path.exists(path):
        return result
    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\n")
        stripped = line.strip()

        m = re.match(r"if\s+description\s+/(.*)/", stripped)
        if m:
            pattern_str = m.group(1)
            # Look for preceding comment(s)
            comment = ""
            own_iban_filter = ""
            # Check up to 2 preceding comment lines
            for back in range(1, 3):
                if i - back >= 0:
                    prev = lines[i - back].strip()
                    if prev.startswith("# eigen:"):
                        own_iban_filter = prev[len("# eigen:"):].strip()
                    elif prev.startswith("# ---"):
                        comment = prev.strip("# -").strip()

            # Next non-empty line should be account2
            i += 1
            while i < len(lines) and lines[i].strip() == "":
                i += 1
            account = ""
            if i < len(lines):
                acct_line = lines[i].strip()
                if acct_line.startswith("account2 "):
                    account = acct_line[len("account2 "):].strip()
            result.append({
                "pattern_str": pattern_str,
                "account": account,
                "comment": comment,
                "own_iban": own_iban_filter,
            })
            i += 1
            continue
        i += 1
    return result


def write_rules_file(raw_rules: list[dict], path: str) -> None:
    """Write rules_raw back to the rules file."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("# regels.rules\n")
            f.write("# Beheerd via web interface.\n\n")
            f.write(f"account2 {DEFAULT_ACCOUNT}\n\n")
            for rule in raw_rules:
                if rule.get("comment"):
                    f.write(f"# --- {rule['comment']} ---\n")
                if rule.get("own_iban"):
                    f.write(f"# eigen:{rule['own_iban']}\n")
                f.write(f"if description /{rule['pattern_str']}/\n")
                f.write(f"  account2 {rule['account']}\n\n")
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def reload_rules() -> None:
    """Reload rules from disk and rebuild compiled list."""
    global rules_default, rules_list, rules_raw, accounts
    rules_default_parsed, rules_list = parse_rules(RULES_PATH)
    if rules_default_parsed:
        rules_default = rules_default_parsed
    rules_raw = parse_rules_raw(RULES_PATH)
    accounts = build_account_list()


def load_custom_accounts() -> list[str]:
    if os.path.exists(ACCOUNTS_PATH):
        with open(ACCOUNTS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def save_custom_accounts(accts: list[str]) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(ACCOUNTS_PATH), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(sorted(set(accts)), f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(tmp, ACCOUNTS_PATH)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def build_account_list() -> list[str]:
    """Build sorted list of known accounts from editable sources only."""
    accts = set()
    # From rules
    for rule in rules_raw:
        if rule["account"]:
            accts.add(rule["account"])
    # From overrides
    for v in overrides.values():
        if v:
            accts.add(v)
    # From custom accounts.json
    for a in load_custom_accounts():
        accts.add(a)
    accts.add(DEFAULT_ACCOUNT)
    return sorted(accts)


def extract_tokens(tx: Transaction) -> list[dict]:
    """Extract clickable tokens from a transaction. Returns list of {text, type}."""
    tokens = []

    # Counterparty IBAN
    if tx.counterparty_iban:
        tokens.append({"text": tx.counterparty_iban, "type": "iban"})

    # Counterparty name
    if tx.counterparty_name:
        tokens.append({"text": tx.counterparty_name, "type": "name"})
        for word in tx.counterparty_name.split():
            word = word.strip(".,;:-()\"'")
            if len(word) >= 3 and word != tx.counterparty_name:
                tokens.append({"text": word, "type": "name"})

    # Description
    if tx.description:
        tokens.append({"text": tx.description, "type": "desc"})
        for word in tx.description.split():
            word = word.strip(".,;:-()\"'")
            if len(word) >= 3 and word != tx.description:
                tokens.append({"text": word, "type": "desc"})

    # Deduplicate while preserving order
    seen = set()
    unique = []
    for t in tokens:
        key = t["text"].upper()
        if key not in seen:
            seen.add(key)
            unique.append(t)
    return unique


def match_pattern(tx: Transaction, pattern_str: str, own_iban_filter: str = "") -> bool:
    """Check if a pattern matches a transaction (same logic as match_transaction).
    If own_iban_filter is set, only match transactions from that account."""
    if own_iban_filter and tx.own_iban != own_iban_filter:
        return False
    parts = [tx.counterparty_name, tx.counterparty_iban, tx.description]
    match_text = " ".join(p for p in parts if p).upper()
    try:
        return bool(re.search(pattern_str, match_text, re.IGNORECASE))
    except re.error:
        return False


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------
def load_data() -> None:
    global transactions, tx_by_id, balances, overrides, rules_default, rules_list, rules_raw, accounts

    # Parse all XML files
    xml_files = sorted(glob.glob(os.path.join(XML_DIR, "*.xml")))
    all_tx: list[Transaction] = []
    all_bal: list[Balance] = []
    for xf in xml_files:
        all_tx.extend(parse_camt(xf))
        all_bal.extend(parse_camt_balances(xf))
    all_tx.sort(key=lambda t: t.date)
    transactions = all_tx
    tx_by_id = {tx_id(t): t for t in transactions}
    balances = sorted(all_bal, key=lambda b: (b.date, b.iban))

    # Parse rules
    if os.path.exists(RULES_PATH):
        rd, rl = parse_rules(RULES_PATH)
        rules_default = rd if rd else DEFAULT_ACCOUNT
        rules_list = rl
    rules_raw = parse_rules_raw(RULES_PATH)

    # Load overrides
    overrides = load_overrides()

    # Build account list
    accounts = build_account_list()

    print(f"Loaded {len(transactions)} transactions, {len(balances)} balances, "
          f"{len(rules_raw)} rules, {len(overrides)} overrides, {len(accounts)} accounts")


def derive_year(txs: list[Transaction]) -> str:
    """Derive the most common year from transaction dates."""
    if not txs:
        return str(__import__("datetime").date.today().year)
    years = Counter(tx.date[:4] for tx in txs if tx.date)
    return years.most_common(1)[0][0]


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------
def create_app(data_dir: str, config_dir: str, xml_subdir: str | None = None) -> Flask:
    """Create and configure the Flask application.

    Args:
        data_dir: Directory containing XML files, overrides.json, camt.journal
        config_dir: Directory containing regels.rules and accounts.json
                     (fallback: data_dir if files exist there)
        xml_subdir: Optional subdirectory of data_dir for XML files (legacy mode)
    """
    global RULES_PATH, OVERRIDES_PATH, JOURNAL_PATH, ACCOUNTS_PATH, XML_DIR, YEAR

    data_dir = os.path.abspath(data_dir)
    config_dir = os.path.abspath(config_dir)

    # XML directory
    if xml_subdir:
        XML_DIR = os.path.join(data_dir, xml_subdir)
    else:
        XML_DIR = data_dir

    # Rules path: data_dir fallback, then config_dir
    if os.path.exists(os.path.join(data_dir, "regels.rules")):
        RULES_PATH = os.path.join(data_dir, "regels.rules")
    else:
        RULES_PATH = os.path.join(config_dir, "regels.rules")

    # Accounts path: data_dir fallback, then config_dir
    if os.path.exists(os.path.join(data_dir, "accounts.json")):
        ACCOUNTS_PATH = os.path.join(data_dir, "accounts.json")
    else:
        ACCOUNTS_PATH = os.path.join(config_dir, "accounts.json")

    # Always in data_dir
    OVERRIDES_PATH = os.path.join(data_dir, "overrides.json")
    JOURNAL_PATH = os.path.join(data_dir, "camt.journal")

    # YEAR: from xml_subdir, env var, or derived from data
    if xml_subdir:
        YEAR = xml_subdir
    else:
        YEAR = os.environ.get("CAMT_YEAR", "")

    app = Flask(__name__)

    with app.app_context():
        load_data()

    # Derive YEAR from transaction data if not set
    if not YEAR:
        YEAR = derive_year(transactions)

    app.config["CAMT_YEAR"] = YEAR

    print(f"Data dir: {data_dir}")
    print(f"Config dir: {config_dir}")
    print(f"XML dir: {XML_DIR}")
    print(f"Rules: {RULES_PATH}")
    print(f"Accounts: {ACCOUNTS_PATH}")
    print(f"Year: {YEAR}")

    # -----------------------------------------------------------------
    # Page routes
    # -----------------------------------------------------------------
    @app.route("/")
    def index():
        """Transaction list with filters and pagination."""
        q = request.args.get("q", "").strip()
        acct_filter = request.args.get("account", "").strip()
        source_filter = request.args.get("source", "").strip()
        iban_filter = request.args.get("iban", "").strip()
        direction_filter = request.args.get("direction", "").strip()
        page = max(1, int(request.args.get("page", 1)))
        per_page = 50

        filtered = []
        for tx in transactions:
            cat, source = effective_category(tx)

            if acct_filter and cat != acct_filter:
                continue
            if source_filter and source != source_filter:
                continue
            if iban_filter and tx.counterparty_iban != iban_filter:
                continue
            if direction_filter and tx.direction != direction_filter:
                continue
            if q:
                search_text = " ".join([
                    tx.counterparty_name, tx.counterparty_iban,
                    tx.description, cat,
                ]).upper()
                if q.upper() not in search_text:
                    continue

            filtered.append({
                "tx": tx,
                "id": tx_id(tx),
                "category": cat,
                "source": source,
            })

        total = len(filtered)
        total_pages = max(1, (total + per_page - 1) // per_page)
        page = min(page, total_pages)
        start = (page - 1) * per_page
        page_items = filtered[start:start + per_page]

        all_cats = sorted({effective_category(tx)[0] for tx in transactions})

        return render_template(
            "transactions.html",
            items=page_items,
            page=page,
            total_pages=total_pages,
            total=total,
            q=q,
            acct_filter=acct_filter,
            source_filter=source_filter,
            iban_filter=iban_filter,
            direction_filter=direction_filter,
            all_categories=all_cats,
            all_accounts=accounts,
            clean_desc=clean_desc,
        )

    @app.route("/tx/<tid>")
    def transaction_detail(tid):
        """Transaction detail with one-off override."""
        tx = tx_by_id.get(tid)
        if not tx:
            return "Transactie niet gevonden", 404

        cat, source = effective_category(tx)
        tokens = extract_tokens(tx)

        return render_template(
            "transaction_detail.html",
            tx=tx,
            tid=tid,
            category=cat,
            source=source,
            tokens=tokens,
            has_override=tid in overrides,
            accounts=accounts,
            clean_desc=clean_desc,
        )

    @app.route("/rules")
    def rules_overview():
        """Rules overview with match counts."""
        rules_info = []
        for i, rule in enumerate(rules_raw):
            match_count = 0
            ibans: set[str] = set()
            names: set[str] = set()
            for tx in transactions:
                if match_pattern(tx, rule["pattern_str"], rule.get("own_iban", "")):
                    match_count += 1
                    if tx.counterparty_iban:
                        ibans.add(tx.counterparty_iban)
                    if tx.counterparty_name:
                        names.add(tx.counterparty_name)
            rules_info.append({
                "index": i,
                "pattern": rule["pattern_str"],
                "account": rule["account"],
                "comment": rule.get("comment", ""),
                "own_iban": rule.get("own_iban", ""),
                "match_count": match_count,
                "ibans": sorted(ibans)[:5],
                "names": sorted(names)[:5],
            })
        return render_template("rules.html", rules=rules_info)

    @app.route("/rules/<int:index>")
    def rule_edit(index):
        """Rule editor with token-selection UI."""
        if index < 0 or index >= len(rules_raw):
            return "Regel niet gevonden", 404
        rule = rules_raw[index]

        matching = []
        for tx in transactions:
            if match_pattern(tx, rule["pattern_str"], rule.get("own_iban", "")):
                matching.append({
                    "tx": tx,
                    "id": tx_id(tx),
                })

        own_ibans = sorted({tx.own_iban for tx in transactions if tx.own_iban})

        return render_template(
            "rule_edit.html",
            rule=rule,
            index=index,
            matching=matching,
            match_count=len(matching),
            accounts=accounts,
            own_ibans=own_ibans,
            is_new=False,
            tokens=[],
            clean_desc=clean_desc,
        )

    @app.route("/rules/new")
    def rule_new():
        """New rule, optionally prefilled from a transaction."""
        from_tx_id = request.args.get("from_tx", "")
        tokens = []
        source_tx = None

        if from_tx_id and from_tx_id in tx_by_id:
            source_tx = tx_by_id[from_tx_id]
            tokens = extract_tokens(source_tx)

        rule = {"pattern_str": "", "account": "", "comment": "", "own_iban": ""}

        own_ibans = sorted({tx.own_iban for tx in transactions if tx.own_iban})

        return render_template(
            "rule_edit.html",
            rule=rule,
            index=-1,
            matching=[],
            match_count=0,
            accounts=accounts,
            own_ibans=own_ibans,
            is_new=True,
            tokens=tokens,
            source_tx=source_tx,
            from_tx_id=from_tx_id,
            clean_desc=clean_desc,
        )

    @app.route("/categories")
    def categories_page():
        """Category management page."""
        usage: dict[str, int] = {}
        totals: dict[str, float] = {}
        for tx in transactions:
            cat, _ = effective_category(tx)
            usage[cat] = usage.get(cat, 0) + 1
            signed = tx.amount if tx.direction == "CRDT" else -tx.amount
            totals[cat] = totals.get(cat, 0.0) + signed
        rule_count: dict[str, int] = {}
        rule_indices: dict[str, list[int]] = {}
        for i, rule in enumerate(rules_raw):
            a = rule["account"]
            rule_count[a] = rule_count.get(a, 0) + 1
            rule_indices.setdefault(a, []).append(i)

        cats = []
        for acct in accounts:
            cats.append({
                "name": acct,
                "tx_count": usage.get(acct, 0),
                "total_amount": totals.get(acct, 0.0),
                "rule_count": rule_count.get(acct, 0),
                "rule_indices": rule_indices.get(acct, []),
            })
        return render_template("categories.html", categories=cats)

    @app.route("/categorize")
    def categorize_page():
        """Triage: walk through uncategorized transactions one by one."""
        uncategorized = []
        for tx in transactions:
            _, source = effective_category(tx)
            if source == "default":
                uncategorized.append({"tx": tx, "id": tx_id(tx)})

        total = len(uncategorized)
        idx = max(0, int(request.args.get("idx", 0)))
        if idx >= total:
            idx = max(0, total - 1)

        current = uncategorized[idx] if uncategorized else None
        tokens = extract_tokens(current["tx"]) if current else []

        own_ibans = sorted({tx.own_iban for tx in transactions if tx.own_iban})

        if current:
            direction = current["tx"].direction
            if direction == "DBIT":
                filtered_accounts = [a for a in accounts if not a.startswith("inkomsten:")]
            else:
                filtered_accounts = [a for a in accounts if not a.startswith("uitgaven:")]
        else:
            filtered_accounts = accounts

        return render_template(
            "categorize.html",
            current=current,
            tokens=tokens,
            idx=idx,
            total=total,
            accounts=filtered_accounts,
            all_accounts=accounts,
            own_ibans=own_ibans,
            clean_desc=clean_desc,
        )

    @app.route("/generate")
    def generate_page():
        """Journal generation page."""
        stats = {"rule": 0, "override": 0, "default": 0}
        for tx in transactions:
            _, source = effective_category(tx)
            stats[source] = stats.get(source, 0) + 1

        own_ibans = {tx.own_iban for tx in transactions if tx.own_iban}
        internal_count = sum(1 for tx in transactions
                             if tx.direction == "CRDT" and tx.counterparty_iban in own_ibans)

        return render_template(
            "generate.html",
            total=len(transactions),
            balance_count=len(balances),
            internal_count=internal_count,
            stats=stats,
            journal_path=JOURNAL_PATH,
        )

    # -----------------------------------------------------------------
    # API routes
    # -----------------------------------------------------------------
    @app.route("/api/override", methods=["POST"])
    def api_override_set():
        """Set an override for a transaction."""
        data = request.get_json()
        tid = data.get("tx_id", "")
        account = data.get("account", "").strip()
        if not tid or not account:
            return jsonify({"error": "tx_id and account required"}), 400
        if tid not in tx_by_id:
            return jsonify({"error": "Unknown transaction"}), 404

        overrides[tid] = account
        save_overrides(overrides)
        global accounts
        accounts = build_account_list()
        return jsonify({"ok": True, "tx_id": tid, "account": account})

    @app.route("/api/override/<tid>", methods=["DELETE"])
    def api_override_delete(tid):
        """Remove an override."""
        if tid in overrides:
            del overrides[tid]
            save_overrides(overrides)
        return jsonify({"ok": True})

    @app.route("/api/rule", methods=["POST"])
    def api_rule_create():
        """Create a new rule."""
        data = request.get_json()
        pattern_str = data.get("pattern", "").strip()
        account = data.get("account", "").strip()
        if not pattern_str or not account:
            return jsonify({"error": "pattern and account required"}), 400

        try:
            re.compile(pattern_str, re.IGNORECASE)
        except re.error as e:
            return jsonify({"error": f"Invalid regex: {e}"}), 400

        rules_raw.append({
            "pattern_str": pattern_str,
            "account": account,
            "comment": account,
            "own_iban": data.get("own_iban", "").strip(),
        })
        write_rules_file(rules_raw, RULES_PATH)
        reload_rules()
        return jsonify({"ok": True, "index": len(rules_raw) - 1})

    @app.route("/api/rule/<int:index>", methods=["PUT"])
    def api_rule_update(index):
        """Update an existing rule."""
        if index < 0 or index >= len(rules_raw):
            return jsonify({"error": "Rule not found"}), 404

        data = request.get_json()
        pattern_str = data.get("pattern", "").strip()
        account = data.get("account", "").strip()
        if not pattern_str or not account:
            return jsonify({"error": "pattern and account required"}), 400

        try:
            re.compile(pattern_str, re.IGNORECASE)
        except re.error as e:
            return jsonify({"error": f"Invalid regex: {e}"}), 400

        rules_raw[index]["pattern_str"] = pattern_str
        rules_raw[index]["account"] = account
        rules_raw[index]["own_iban"] = data.get("own_iban", "").strip()
        if "comment" in data:
            rules_raw[index]["comment"] = data["comment"]

        write_rules_file(rules_raw, RULES_PATH)
        reload_rules()
        return jsonify({"ok": True})

    @app.route("/api/rule/<int:index>", methods=["DELETE"])
    def api_rule_delete(index):
        """Delete a rule."""
        if index < 0 or index >= len(rules_raw):
            return jsonify({"error": "Rule not found"}), 404

        rules_raw.pop(index)
        write_rules_file(rules_raw, RULES_PATH)
        reload_rules()
        return jsonify({"ok": True})

    @app.route("/api/preview_rule")
    def api_preview_rule():
        """Live preview: which transactions match this pattern."""
        pattern_str = request.args.get("pattern", "").strip()
        own_iban_filter = request.args.get("own_iban", "").strip()
        if not pattern_str:
            return jsonify({"matches": [], "count": 0})

        try:
            re.compile(pattern_str, re.IGNORECASE)
        except re.error:
            return jsonify({"matches": [], "count": 0, "error": "Invalid regex"})

        matches = []
        for tx in transactions:
            if match_pattern(tx, pattern_str, own_iban_filter):
                matches.append({
                    "id": tx_id(tx),
                    "date": tx.date,
                    "amount": fmt_amount(tx.amount),
                    "direction": tx.direction,
                    "counterparty_name": tx.counterparty_name or "\u2014",
                    "counterparty_iban": tx.counterparty_iban or "",
                    "description": clean_desc(tx.description),
                })

        return jsonify({"matches": matches, "count": len(matches)})

    @app.route("/api/generate", methods=["POST"])
    def api_generate():
        """Generate the journal file."""
        data = request.get_json() or {}
        skip_internal_crdt = data.get("skip_internal_crdt", False)

        own_ibans = {tx.own_iban for tx in transactions if tx.own_iban}
        stats = {"rule": 0, "override": 0, "default": 0}
        skipped = 0
        written = 0

        with open(JOURNAL_PATH, "w", encoding="utf-8", newline="\n") as out:
            for tx in transactions:
                cat, source = effective_category(tx)

                if skip_internal_crdt and tx.direction == "CRDT" and tx.counterparty_iban in own_ibans:
                    skipped += 1
                    continue

                stats[source] = stats.get(source, 0) + 1
                written += 1
                bank_acct = f"activa:bank:abn:{tx.own_iban}"

                payee = tx.counterparty_name or clean_desc(tx.description) or "Onbekend"

                notes = []
                if tx.counterparty_iban:
                    notes.append(f"Tegenrekening: {tx.counterparty_iban}")
                if tx.description:
                    notes.append(f"Omschrijving: {clean_desc(tx.description)}")
                note_lines = "\n".join(f"    ; {n}" for n in notes)

                if tx.direction == "DBIT":
                    t = f"{tx.date} {payee}\n"
                    t += f"    {cat}  {fmt_amount(tx.amount)} {tx.currency}\n"
                    t += f"    {bank_acct}\n"
                else:
                    t = f"{tx.date} {payee}\n"
                    t += f"    {bank_acct}  {fmt_amount(tx.amount)} {tx.currency}\n"
                    t += f"    {cat}\n"

                if note_lines:
                    t += note_lines + "\n"
                t += "\n"
                out.write(t)

            # Balance assertions
            if balances:
                out.write("; ---------- Saldo-asserties ----------\n\n")
                for bal in balances:
                    bank_acct = f"activa:bank:abn:{bal.iban}"
                    t = f"{bal.date} Saldo-assertie\n"
                    t += f"    {bank_acct}  0 {bal.currency} = {fmt_amount(bal.amount)} {bal.currency}\n"
                    t += f"    eigen vermogen:saldo-controle\n\n"
                    out.write(t)

        return jsonify({
            "ok": True,
            "path": JOURNAL_PATH,
            "total": written,
            "skipped": skipped,
            "balances": len(balances),
            "stats": stats,
        })

    @app.route("/api/accounts")
    def api_accounts():
        """Account list for autocomplete."""
        return jsonify(accounts)

    @app.route("/api/rules/merge", methods=["POST"])
    def api_rules_merge():
        """Merge multiple rules for the same category into one OR-pattern."""
        data = request.get_json()
        account = data.get("account", "").strip()
        if not account:
            return jsonify({"error": "account required"}), 400

        indices = [i for i, r in enumerate(rules_raw) if r["account"] == account]
        if len(indices) < 2:
            return jsonify({"error": "Minder dan 2 regels om samen te voegen"}), 400

        patterns = [rules_raw[i]["pattern_str"] for i in indices]

        simple = all(not re.search(r"\(\?[=!]", p) for p in patterns)

        if simple:
            all_tokens = []
            for p in patterns:
                all_tokens.extend(t.strip() for t in p.split("|") if t.strip())
            seen: set[str] = set()
            unique: list[str] = []
            for t in all_tokens:
                if t.upper() not in seen:
                    seen.add(t.upper())
                    unique.append(t)
            merged_pattern = "|".join(unique)
        else:
            merged_pattern = "|".join(f"({p})" for p in patterns)

        first_idx = indices[0]
        rules_raw[first_idx]["pattern_str"] = merged_pattern

        for idx in reversed(indices[1:]):
            rules_raw.pop(idx)

        write_rules_file(rules_raw, RULES_PATH)
        reload_rules()
        return jsonify({"ok": True, "index": first_idx, "pattern": merged_pattern})

    @app.route("/api/category", methods=["POST"])
    def api_category_add():
        """Add a new category."""
        data = request.get_json()
        name = data.get("name", "").strip()
        if not name:
            return jsonify({"error": "name required"}), 400
        custom = load_custom_accounts()
        if name not in custom:
            custom.append(name)
            save_custom_accounts(custom)
        global accounts
        accounts = build_account_list()
        return jsonify({"ok": True, "name": name})

    @app.route("/api/category/rename", methods=["POST"])
    def api_category_rename():
        """Rename a category across rules and overrides."""
        data = request.get_json()
        old = data.get("old", "").strip()
        new = data.get("new", "").strip()
        if not old or not new:
            return jsonify({"error": "old and new required"}), 400

        changed_rules = 0
        changed_overrides = 0

        for rule in rules_raw:
            if rule["account"] == old:
                rule["account"] = new
                if rule.get("comment") == old:
                    rule["comment"] = new
                changed_rules += 1
        if changed_rules:
            write_rules_file(rules_raw, RULES_PATH)
            reload_rules()

        for tid, acct in list(overrides.items()):
            if acct == old:
                overrides[tid] = new
                changed_overrides += 1
        if changed_overrides:
            save_overrides(overrides)

        custom = load_custom_accounts()
        if old in custom:
            custom.remove(old)
        if new not in custom:
            custom.append(new)
        save_custom_accounts(custom)

        global accounts
        accounts = build_account_list()
        return jsonify({
            "ok": True,
            "changed_rules": changed_rules,
            "changed_overrides": changed_overrides,
        })

    @app.route("/api/category/<path:name>", methods=["DELETE"])
    def api_category_delete(name):
        """Remove a category from the custom accounts list."""
        custom = load_custom_accounts()
        custom = [a for a in custom if a != name]
        save_custom_accounts(custom)

        global accounts
        accounts = build_account_list()
        return jsonify({"ok": True})

    # -----------------------------------------------------------------
    # Export helpers
    # -----------------------------------------------------------------
    COLUMN_LEVELS = {
        "minimal": ["Datum", "Bedrag", "Tegenpartij", "Omschrijving"],
        "standard": ["Datum", "Bedrag", "Tegenpartij", "Omschrijving", "Tegenpartij IBAN"],
        "all": ["Datum", "Bedrag", "Valuta", "Richting", "Tegenpartij", "Tegenpartij IBAN",
                "Omschrijving", "Eigen IBAN", "Bankreferentie", "Categorie", "Bron"],
    }

    def get_column_headers(columns: str) -> list[str]:
        return COLUMN_LEVELS.get(columns, COLUMN_LEVELS["standard"])

    def export_tx_row(tx: Transaction, category: str, source: str, columns: str) -> list[str]:
        signed_amount = f"{tx.amount:.2f}" if tx.direction == "CRDT" else f"-{tx.amount:.2f}"
        if columns == "minimal":
            return [tx.date, signed_amount, tx.counterparty_name or "", clean_desc(tx.description)]
        elif columns == "all":
            return [
                tx.date, signed_amount, tx.currency, tx.direction,
                tx.counterparty_name or "", tx.counterparty_iban or "",
                clean_desc(tx.description), tx.own_iban or "", tx.bank_ref or "",
                category, source,
            ]
        else:
            return [
                tx.date, signed_amount, tx.counterparty_name or "",
                clean_desc(tx.description), tx.counterparty_iban or "",
            ]

    def format_org(sections, headers):
        lines = []
        for title, rows in sections:
            if title:
                lines.append(f"* {title}")
                lines.append("")
            total = sum(float(r[1]) for r in rows if r[1])
            total_row = ["Totaal", f"{total:.2f}"] + [""] * (len(headers) - 2)
            all_rows = [headers] + rows + [total_row]
            widths = [max(len(r[i]) for r in all_rows) for i in range(len(headers))]
            sep = "|" + "+".join("-" * (w + 2) for w in widths) + "|"

            def fmt_row(r):
                return "| " + " | ".join(r[i].ljust(widths[i]) for i in range(len(headers))) + " |"
            lines.append(fmt_row(headers))
            lines.append(sep)
            for row in rows:
                lines.append(fmt_row(row))
            lines.append(sep)
            lines.append(fmt_row(total_row))
            lines.append("#+TBLFM: @>$2=vsum(@I..@II);%.2f")
            lines.append("")
        return "\n".join(lines)

    def format_markdown(sections, headers):
        lines = []
        for title, rows in sections:
            if title:
                lines.append(f"## {title}")
                lines.append("")
            lines.append("| " + " | ".join(headers) + " |")
            lines.append("| " + " | ".join("---" for _ in headers) + " |")
            for row in rows:
                lines.append("| " + " | ".join(row) + " |")
            total = sum(float(r[1]) for r in rows if r[1])
            total_row = ["**Totaal**", f"**{total:.2f}**"] + [""] * (len(headers) - 2)
            lines.append("| " + " | ".join(total_row) + " |")
            lines.append("")
        return "\n".join(lines)

    def format_csv_text(sections, headers):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for _, rows in sections:
            writer.writerows(rows)
            total = sum(float(r[1]) for r in rows if r[1])
            total_row = ["Totaal", f"{total:.2f}"] + [""] * (len(headers) - 2)
            writer.writerow(total_row)
        return buf.getvalue()

    @app.route("/api/export")
    def api_export():
        """Export transactions per category as org, markdown or CSV."""
        fmt = request.args.get("format", "").strip().lower()
        columns = request.args.get("columns", "standard").strip().lower()
        category_filter = request.args.get("category", "").strip()

        if fmt not in ("org", "md", "csv"):
            return jsonify({"error": "format must be org, md or csv"}), 400
        if columns not in COLUMN_LEVELS:
            columns = "standard"

        headers = get_column_headers(columns)

        grouped: dict[str, list[list[str]]] = {}
        for tx in transactions:
            cat, source = effective_category(tx)
            if category_filter and cat != category_filter:
                continue
            row = export_tx_row(tx, cat, source, columns)
            grouped.setdefault(cat, []).append(row)

        if category_filter:
            sections = [(category_filter, grouped.get(category_filter, []))]
        else:
            sections = [(cat, grouped[cat]) for cat in sorted(grouped.keys())]

        if fmt == "org":
            content = format_org(sections, headers)
            mimetype = "text/org"
            ext = "org"
        elif fmt == "md":
            content = format_markdown(sections, headers)
            mimetype = "text/markdown"
            ext = "md"
        else:
            content = format_csv_text(sections, headers)
            mimetype = "text/csv"
            ext = "csv"

        if category_filter:
            safe_name = category_filter.replace(":", "-").replace("/", "-")
            filename = f"{safe_name}.{ext}"
        else:
            filename = f"transacties-{YEAR}.{ext}"

        return Response(
            content,
            mimetype=mimetype,
            headers={"Content-Disposition": f"attachment; filename=\"{filename}\""},
        )

    return app
