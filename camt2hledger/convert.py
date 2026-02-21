#!/usr/bin/env python3
"""
convert_camt_to_hledger.py

Converteert CAMT.053 XML-bestanden (ABN AMRO e.a.) naar een hledger journal.
Gebruikt een rules file (hledger `if description /pattern/` formaat) voor categorisatie.

Gebruik:
  python3 convert_camt_to_hledger.py \
      --input camt053_*.xml \
      --rules regels.rules \
      --output bank.journal \
      --bank abn
"""

from __future__ import annotations
import argparse
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass
class Transaction:
    date: str
    amount: float
    currency: str
    direction: str  # DBIT or CRDT
    counterparty_name: str
    counterparty_iban: str
    description: str
    own_iban: str
    bank_ref: str  # AcctSvcrRef — stable unique reference from bank


@dataclass
class Balance:
    date: str
    amount: float
    currency: str
    iban: str


def parse_rules(path: str) -> tuple[str, list[tuple[re.Pattern, str]]]:
    """Parse a rules file. Returns (default_account, [(compiled_pattern, account), ...])."""
    default_account = ""
    rules: list[tuple[re.Pattern, str]] = []

    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\n")
        # strip inline comments (but not inside regex patterns)
        stripped = line.split("#")[0].strip() if not line.strip().startswith("if ") else line.strip()

        # top-level account2 (default)
        if stripped.startswith("account2 ") and not any(
            lines[max(0, j)].strip().startswith("if ") for j in range(max(0, i - 1), i)
        ):
            default_account = stripped[len("account2 "):].strip()
            i += 1
            continue

        # if description /pattern/
        m = re.match(r"if\s+description\s+/(.*)/", stripped)
        if m:
            pattern_str = m.group(1)
            # next line should be account2
            i += 1
            while i < len(lines) and lines[i].strip() == "":
                i += 1
            if i < len(lines):
                acct_line = lines[i].strip()
                if acct_line.startswith("account2 "):
                    account = acct_line[len("account2 "):].strip()
                    try:
                        compiled = re.compile(pattern_str, re.IGNORECASE)
                        rules.append((compiled, account))
                    except re.error:
                        pass
            i += 1
            continue

        i += 1

    return default_account, rules


def parse_camt(path: str) -> list[Transaction]:
    """Parse a CAMT.053 XML file. Auto-detects namespace."""
    tree = ET.parse(path)
    root = tree.getroot()

    # Auto-detect namespace from root Document element
    ns_match = re.match(r"\{(.+)\}", root.tag)
    ns = ns_match.group(1) if ns_match else ""
    nsmap = {"ns": ns} if ns else {}

    def find(element, xpath):
        if ns:
            # Prefix each path component with ns:
            parts = xpath.split("/")
            ns_xpath = "/".join(f"ns:{p}" for p in parts)
            return element.find(ns_xpath, nsmap)
        return element.find(xpath)

    def findtext(element, xpath, default=""):
        el = find(element, xpath)
        return el.text.strip() if el is not None and el.text else default

    transactions: list[Transaction] = []

    # Find all Stmt elements
    for stmt in root.iter(f"{{{ns}}}Stmt" if ns else "Stmt"):
        own_iban = findtext(stmt, "Acct/Id/IBAN")

        for ntry in stmt.iter(f"{{{ns}}}Ntry" if ns else "Ntry"):
            date = findtext(ntry, "BookgDt/Dt")
            if not date:
                continue

            amt_el = find(ntry, "Amt")
            if amt_el is None:
                continue
            amount = float((amt_el.text or "0").strip())
            currency = amt_el.get("Ccy", "EUR")

            direction = findtext(ntry, "CdtDbtInd")
            bank_ref = findtext(ntry, "AcctSvcrRef")

            # Counterparty details from TxDtls
            txdtls = find(ntry, "NtryDtls/TxDtls")
            counterparty_name = ""
            counterparty_iban = ""
            description = ""

            if txdtls is not None:
                if direction == "DBIT":
                    counterparty_name = findtext(txdtls, "RltdPties/Cdtr/Nm")
                    counterparty_iban = findtext(txdtls, "RltdPties/CdtrAcct/Id/IBAN")
                else:
                    counterparty_name = findtext(txdtls, "RltdPties/Dbtr/Nm")
                    counterparty_iban = findtext(txdtls, "RltdPties/DbtrAcct/Id/IBAN")

                description = findtext(txdtls, "RmtInf/Ustrd")

                # Structured remittance info (e.g. Belastingdienst)
                if not description:
                    ref = findtext(txdtls, "RmtInf/Strd/CdtrRefInf/Ref")
                    if ref:
                        description = f"Betalingskenmerk {ref}"

            # Parse AddtlNtryInf — always, for enrichment and fallback
            addtl_el = find(ntry, "AddtlNtryInf")
            addtl = addtl_el.text.strip() if addtl_el is not None and addtl_el.text else ""
            if addtl:
                if addtl.startswith(("BEA,", "GEA,")):
                    # BEA/GEA format: "BEA, Betaalpas  <merchant>,PAS194
                    #   NR:<ref>, dd.mm.yy/hh:mm  <location>"
                    # Extract merchant name between "Betaalpas"/"Geldautomaat" and ",PAS"
                    m = re.search(r"(?:Betaalpas|Geldautomaat)\s+(.+?),PAS", addtl)
                    if m and not counterparty_name:
                        counterparty_name = " ".join(m.group(1).split())
                    # Extract location from end of string
                    loc_m = re.search(r"\d{2}\.\d{2}\.\d{2}/\d{2}:\d{2}\s+(.+)$", addtl)
                    location = " ".join(loc_m.group(1).split()) if loc_m else ""
                    if not description:
                        # Build readable description: "merchant, location"
                        merchant = " ".join(m.group(1).split()) if m else ""
                        if merchant and location:
                            description = f"{merchant}, {location}"
                        elif merchant:
                            description = merchant
                        else:
                            description = " ".join(addtl.split())
                elif addtl.startswith("/"):
                    # SEPA structured: /TRTP/.../NAME/.../IBAN/.../REMI/...
                    # May also contain /ULTD//NAME/... for payment processors
                    fields: dict[str, str] = {}
                    parts = addtl.split("/")
                    i = 1
                    while i < len(parts) - 1:
                        key = parts[i]
                        val = parts[i + 1] if i + 1 < len(parts) else ""
                        # Keep first occurrence (ULTD//NAME/ would overwrite main NAME)
                        if key not in fields:
                            fields[key] = val.strip()
                        i += 2
                    # Ultimate creditor/debtor name (payment processors like Pay.nl)
                    # DBIT: ULTC = ultimate creditor (the real merchant) — useful
                    #        ULTD = ultimate debtor (yourself) — skip
                    # CRDT: ULTD = ultimate debtor (the real payer) — useful
                    #        ULTC = ultimate creditor (yourself) — skip
                    ult_name = ""
                    if direction == "DBIT":
                        ult_match = re.search(r"/ULTC/+NAME/([^/]+)", addtl)
                    else:
                        ult_match = re.search(r"/ULTD/+NAME/([^/]+)", addtl)
                    if ult_match:
                        ult_name = ult_match.group(1).strip()
                    # Prefer full NAME from AddtlNtryInf over truncated Cdtr/Nm
                    if "NAME" in fields:
                        full_name = fields["NAME"]
                        if not counterparty_name or len(full_name) > len(counterparty_name):
                            counterparty_name = full_name
                    # Use ultimate merchant/payer name if available (e.g. Pay.nl → actual merchant)
                    if ult_name:
                        counterparty_name = ult_name
                    if not counterparty_iban and "IBAN" in fields:
                        counterparty_iban = fields["IBAN"]
                    if not description and "REMI" in fields:
                        description = fields["REMI"]
                    # Fallback: use TRTP as description if no REMI
                    if not description and "TRTP" in fields:
                        description = fields["TRTP"]
                else:
                    # Unstructured text (rente, kosten, etc.)
                    if not description:
                        description = " ".join(addtl.split())

            # Last resort: extract counterparty name from description
            if not counterparty_name and description:
                # "ABN AMRO Bank N.V. BasisPakket..." or double-space separated
                m = re.match(r"^((?:[A-Za-z]+[.\s])+(?:N\.V\.|B\.V\.)?)[\s,]", description)
                if not m:
                    m = re.match(r"^([A-Za-z][\w\s.&'-]+?)\s{2,}", description)
                if m:
                    counterparty_name = m.group(1).strip()
                elif description.startswith(("RENTE ", "STORTING ")):
                    counterparty_name = "ABN AMRO Bank"

            transactions.append(Transaction(
                date=date,
                amount=amount,
                currency=currency,
                direction=direction,
                counterparty_name=counterparty_name,
                counterparty_iban=counterparty_iban,
                description=description,
                own_iban=own_iban,
                bank_ref=bank_ref,
            ))

    return transactions


def parse_camt_balances(path: str) -> list[Balance]:
    """Parse closing balances (CLBD) from a CAMT.053 XML file."""
    tree = ET.parse(path)
    root = tree.getroot()

    ns_match = re.match(r"\{(.+)\}", root.tag)
    ns = ns_match.group(1) if ns_match else ""
    nsmap = {"ns": ns} if ns else {}

    def find(element, xpath):
        if ns:
            parts = xpath.split("/")
            ns_xpath = "/".join(f"ns:{p}" for p in parts)
            return element.find(ns_xpath, nsmap)
        return element.find(xpath)

    def findtext(element, xpath, default=""):
        el = find(element, xpath)
        return el.text.strip() if el is not None and el.text else default

    balances: list[Balance] = []

    for stmt in root.iter(f"{{{ns}}}Stmt" if ns else "Stmt"):
        iban = findtext(stmt, "Acct/Id/IBAN")

        for bal in stmt.iter(f"{{{ns}}}Bal" if ns else "Bal"):
            tp = findtext(bal, "Tp/CdOrPrtry/Cd")
            if tp != "CLBD":
                continue
            amt_el = find(bal, "Amt")
            if amt_el is None:
                continue
            amount = float((amt_el.text or "0").strip())
            currency = amt_el.get("Ccy", "EUR")
            cdi = findtext(bal, "CdtDbtInd")
            # DBIT balance means negative (overdraft)
            if cdi == "DBIT":
                amount = -amount
            date = findtext(bal, "Dt/Dt")

            balances.append(Balance(
                date=date,
                amount=amount,
                currency=currency,
                iban=iban,
            ))

    return balances


def match_transaction(
    tx: Transaction,
    rules: list[tuple[re.Pattern, str]],
    default_account: str,
) -> str:
    """Match a transaction against rules. First match wins."""
    # Build description string for matching: uppercase concatenation
    parts = [tx.counterparty_name, tx.counterparty_iban, tx.description]
    match_text = " ".join(p for p in parts if p).upper()

    for pattern, account in rules:
        if pattern.search(match_text):
            return account

    return default_account


def clean_desc(desc: str) -> str:
    d = " ".join((desc or "").split())
    return d[:120] + ("…" if len(d) > 120 else "")


def fmt_amount(x: float) -> str:
    return f"{x:.2f}"


def write_journal(
    transactions: list[Transaction],
    rules: list[tuple[re.Pattern, str]],
    default_account: str,
    bank: str,
    output: str,
    balances: list[Balance] | None = None,
    skip_internal_crdt: bool = False,
) -> int:
    """Write hledger journal from transactions, with optional balance assertions.
    Returns number of skipped internal CRDT transactions."""
    own_ibans = {tx.own_iban for tx in transactions if tx.own_iban}
    skipped = 0

    with open(output, "w", encoding="utf-8", newline="\n") as out:
        for tx in transactions:
            if skip_internal_crdt and tx.direction == "CRDT" and tx.counterparty_iban in own_ibans:
                skipped += 1
                continue
            category = match_transaction(tx, rules, default_account)
            bank_acct = f"activa:bank:{bank}:{tx.own_iban}"

            # Payee: counterparty name or description
            payee = tx.counterparty_name or clean_desc(tx.description) or "Onbekend"

            # Notes
            notes = []
            if tx.counterparty_iban:
                notes.append(f"Tegenrekening: {tx.counterparty_iban}")
            if tx.description:
                notes.append(f"Omschrijving: {clean_desc(tx.description)}")
            note_lines = "\n".join(f"    ; {n}" for n in notes)

            # Posting logic (same pattern as convert_banktrans_to_hledger.py)
            if tx.direction == "DBIT":
                t = f"{tx.date} {payee}\n"
                t += f"    {category}  {fmt_amount(tx.amount)} {tx.currency}\n"
                t += f"    {bank_acct}\n"
            else:
                # CRDT
                if category.startswith("inkomsten:"):
                    t = f"{tx.date} {payee}\n"
                    t += f"    {bank_acct}  {fmt_amount(tx.amount)} {tx.currency}\n"
                    t += f"    {category}\n"
                else:
                    # refund
                    t = f"{tx.date} {payee}\n"
                    t += f"    {bank_acct}  {fmt_amount(tx.amount)} {tx.currency}\n"
                    t += f"    {category}\n"

            if note_lines:
                t += note_lines + "\n"
            t += "\n"
            out.write(t)

        # Balance assertions (CLBD closing balances from CAMT.053)
        if balances:
            out.write("; ---------- Saldo-asserties ----------\n\n")
            for bal in sorted(balances, key=lambda b: (b.date, b.iban)):
                bank_acct = f"activa:bank:{bank}:{bal.iban}"
                t = f"{bal.date} Saldo-assertie\n"
                t += f"    {bank_acct}  0 {bal.currency} = {fmt_amount(bal.amount)} {bal.currency}\n"
                t += f"    eigen vermogen:saldo-controle\n\n"
                out.write(t)

    return skipped


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Converteer CAMT.053 XML naar hledger journal"
    )
    ap.add_argument("--input", required=True, nargs="+",
                    help="Een of meer CAMT.053 XML-bestanden")
    ap.add_argument("--rules", required=True,
                    help="Rules file (hledger if description /pattern/ formaat)")
    ap.add_argument("--output", required=True,
                    help="Output journal bestand")
    ap.add_argument("--bank", default="abn",
                    help="Label in accountnaam: activa:bank:<bank>:<IBAN> (default: abn)")
    ap.add_argument("--default-account", default="te-categoriseren",
                    help="Fallback account als geen rule matcht (default: te-categoriseren)")
    ap.add_argument("--skip-internal-crdt", action="store_true",
                    help="CRDT-kant van interne overboekingen overslaan (deduplicatie)")
    args = ap.parse_args()

    # Parse rules
    rules_default, rules = parse_rules(args.rules)
    default_account = rules_default if rules_default else args.default_account

    # Parse all input files
    all_transactions: list[Transaction] = []
    all_balances: list[Balance] = []
    for input_file in args.input:
        txs = parse_camt(input_file)
        all_transactions.extend(txs)
        all_balances.extend(parse_camt_balances(input_file))
        print(f"  {input_file}: {len(txs)} transacties")

    # Sort by date
    all_transactions.sort(key=lambda tx: tx.date)

    # Write journal
    skipped = write_journal(all_transactions, rules, default_account, args.bank, args.output,
                            balances=all_balances,
                            skip_internal_crdt=args.skip_internal_crdt)
    written = len(all_transactions) - skipped
    msg = f"Geschreven: {args.output} ({written} transacties, {len(all_balances)} saldo-asserties)"
    if skipped:
        msg += f", {skipped} interne CRDT overgeslagen"
    print(msg)


if __name__ == "__main__":
    main()
