"""Reproduce a small, complete-invoice subset from UCI's real transaction archive.

Developer-only dependency: openpyxl. Runtime imports use the bundled JSON, offline.
No delivery date, return reason, refund decision or sale/cancellation pairing is inferred.
"""

import hashlib
import io
import json
import urllib.request
import zipfile
from collections import OrderedDict
from decimal import Decimal
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent
URL = "https://archive.ics.uci.edu/static/public/352/online%2Bretail.zip"
ARCHIVE_SHA256 = "f5385cbb54bbebf7196389109c6b0621faab0c304e3702548165e71c84aede8b"


def prepare():
    archive = ROOT / ".cache" / "uci-online-retail.zip"
    archive.parent.mkdir(exist_ok=True)
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=60) as source:
            archive.write_bytes(source.read())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != ARCHIVE_SHA256:
        raise ValueError("Source archive changed; review it before updating the pinned checksum")
    with zipfile.ZipFile(archive) as zipped:
        workbook_bytes = zipped.read("Online Retail.xlsx")
    workbook = load_workbook(io.BytesIO(workbook_bytes), read_only=True, data_only=True)
    groups = OrderedDict()
    rows_seen = 0
    for row_number, row in enumerate(workbook.active.iter_rows(min_row=2, values_only=True), 2):
        rows_seen += 1
        invoice, stock, description, quantity, date, price, customer, country = row
        key = str(invoice)
        group = groups.setdefault(key, {"invoice_no": key, "lines": [], "valid": True})
        amount = Decimal(str(price or 0))
        valid = (
            isinstance(description, str)
            and bool(description.strip())
            and isinstance(quantity, (float, int))
            and quantity == int(quantity)
            and 1 <= abs(quantity) <= 40
            and Decimal("0.10") <= amount <= 100
            and amount * 100 == (amount * 100).to_integral_value()
            and customer is not None
            and date is not None
        )
        group["valid"] &= valid
        if valid:
            group["lines"].append(
                {
                    "source_row": row_number,
                    "invoice_no": key,
                    "stock_code": str(stock),
                    "description": description.strip(),
                    "quantity": int(quantity),
                    "invoice_date": date.isoformat(),
                    "unit_price": str(amount),
                    "customer_id": str(int(customer)),
                    "country": country,
                    "currency": "GBP",
                }
            )
    workbook.close()
    sales, cancellations = [], []
    for group in groups.values():
        if not group["valid"] or not 1 <= len(group["lines"]) <= 6:
            continue
        lines = group["lines"]
        if len({(r["customer_id"], r["invoice_date"], r["country"]) for r in lines}) != 1:
            continue
        cancel = group["invoice_no"].upper().startswith("C")
        if cancel and all(r["quantity"] < 0 for r in lines) and len(cancellations) < 4:
            cancellations.append({"invoice_no": group["invoice_no"], "lines": lines})
        elif not cancel and all(r["quantity"] > 0 for r in lines) and len(sales) < 12:
            sales.append({"invoice_no": group["invoice_no"], "lines": lines})
    if len(sales) != 12 or len(cancellations) != 4:
        raise ValueError("Expected source subset not found")
    dataset = {"sales": sales, "cancellation_invoices": cancellations}
    destination = ROOT / "datasets" / "uci-online-retail"
    destination.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(dataset, ensure_ascii=False, indent=2) + "\n").encode()
    (destination / "records.json").write_bytes(payload)
    manifest = {
        "id": "uci-online-retail-v1",
        "name": "UCI Online Retail",
        "creator": "Daqing Chen",
        "citation": "Chen, D. (2015). Online Retail. UCI Machine Learning Repository.",
        "doi": "https://doi.org/10.24432/C5BW33",
        "source_url": "https://archive.ics.uci.edu/dataset/352/online+retail",
        "download_url": URL,
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "archive_sha256": digest,
        "workbook_sha256": hashlib.sha256(workbook_bytes).hexdigest(),
        "records_sha256": hashlib.sha256(payload).hexdigest(),
        "original_rows": rows_seen,
        "sale_invoices": len(sales),
        "cancellation_invoices": len(cancellations),
        "selected_rows": sum(len(g["lines"]) for g in sales + cancellations),
        "selection": "First 12 complete positive sale invoices and first 4 complete C-prefixed negative cancellation invoices in workbook order; 1-6 lines, complete customer/description/date, abs quantity 1-40, GBP unit price 0.10-100 with exact two-decimal representation. No partial invoices.",
        "missing_fields": [
            "delivery_time",
            "quality_evidence",
            "return_reason",
            "refund_decision",
            "original_invoice_link_for_cancellation",
        ],
        "scope": "Real UK historical transactions, not Chinese after-sales tickets. Cancellation invoices are source evidence only; not paired to sales and not converted into new actionable refund requests.",
    }
    (destination / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "invoices": len(sales),
                "cancellation_invoices": len(cancellations),
                "selected_rows": manifest["selected_rows"],
                "source_rows": rows_seen,
                "sha256": manifest["records_sha256"],
            }
        )
    )


if __name__ == "__main__":
    prepare()
