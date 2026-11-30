"""Generate dependency-free, self-authored practice PDFs for the checked-in demo."""
from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(path: Path, pages: list[list[str]]) -> None:
    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    page_ids = [4 + i * 2 for i in range(len(pages))]
    objects.append(f"<< /Type /Pages /Kids [{' '.join(f'{i} 0 R' for i in page_ids)}] /Count {len(pages)} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for index, lines in enumerate(pages):
        page_id = page_ids[index]
        stream_id = page_id + 1
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {stream_id} 0 R >>".encode())
        commands = ["BT", "/F1 12 Tf", "54 738 Td", "16 TL"]
        for i, line in enumerate(lines):
            if i:
                commands.append("T*")
            commands.append(f"({escape(line)}) Tj")
        commands.append("ET")
        content = "\n".join(commands).encode("latin-1")
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
    output = bytearray(b"%PDF-1.4\n% FormSaathi self-authored practice document\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{number} 0 obj\n".encode())
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects)+1}\n".encode())
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(output)


def main() -> None:
    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    make_pdf(assets / "practice-pension.pdf", [
        ["FORMSAATHI PRACTICE EXAMPLE - NOT AN OFFICIAL FORM", "Senior Pension Assistance Practice Form", "Applicant's full name: ______________________________", "Date of birth (DD-MM-YYYY): _________________________", "Residential address: ________________________________", "This document has no government validity."],
        ["FORMSAATHI PRACTICE EXAMPLE - PAGE 2", "Bank account number: _________________________________", "Type this value privately; do not dictate it.", "Suggested practice documents: proof of age and address.", "No eligibility, fee, deadline, or submission is stated."],
    ])
    make_pdf(assets / "practice-ration-card.pdf", [
        ["FORMSAATHI PRACTICE EXAMPLE - NOT AN OFFICIAL FORM", "Ration Card Update Practice Form", "Head of household name: _____________________________", "Ration card number: _________________________________", "Update requested: Address / Family member / Name correction", "This document has no government validity."],
        ["FORMSAATHI PRACTICE EXAMPLE - PAGE 2", "Reason for update: __________________________________", "Suggested practice documents: existing card copy.", "Use an address proof only when practising an address change.", "No eligibility, fee, deadline, or submission is stated."],
    ])


if __name__ == "__main__":
    main()
