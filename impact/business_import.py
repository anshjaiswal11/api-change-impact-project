import csv
import io

from pydantic import ValidationError

from .business_models import CustomerInput


MAX_CSV_BYTES = 262_144
MAX_CSV_ROWS = 500


def parse_customers_csv(body: bytes) -> list[CustomerInput]:
    if len(body) > MAX_CSV_BYTES:
        raise ValueError("CSV exceeds 256 KiB.")
    try:
        reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""), strict=True)
        header = reader.fieldnames or []
        required = {"customer_id", "organization_name"}
        if len(header) != len(set(header)) or not required.issubset(header) or set(header) - CustomerInput.model_fields.keys():
            raise ValueError("CSV must have unique supported columns including customer_id and organization_name.")
        seen = set()
        accounts = []
        for line, row in enumerate(reader, 2):
            if len(accounts) >= MAX_CSV_ROWS:
                raise ValueError("CSV exceeds 500 customer rows.")
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"Incorrect column count at CSV row {line}.")
            fields = {key: value.strip() for key, value in row.items() if value.strip()}
            if any(value.startswith(("=", "+", "-", "@")) for value in fields.values()):
                raise ValueError(f"Formula-like values are prohibited at CSV row {line}.")
            try:
                account = CustomerInput.model_validate(fields)
            except ValidationError:
                raise ValueError(f"Invalid customer data at CSV row {line}.") from None
            if account.customer_id in seen:
                raise ValueError(f"Duplicate customer ID at CSV row {line}.")
            seen.add(account.customer_id)
            accounts.append(account)
        if not accounts:
            raise ValueError("CSV contains no customer accounts.")
        return accounts
    except (UnicodeError, csv.Error):
        raise ValueError("Supply valid UTF-8 CSV with a header.") from None
