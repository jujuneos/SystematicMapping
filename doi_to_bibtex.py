#!/usr/bin/env python3
"""
doi_to_bibtex_en.py
===================

Reads a list of DOIs (one per line, in a header-less .csv file) and generates
a .bib file with the full citation of each article, including the abstract
when available.

Sources queried:
    1. CrossRef API  (https://api.crossref.org)  -> metadata + abstract (when present, as JATS XML)
    2. Semantic Scholar API (https://api.semanticscholar.org) -> fallback for the abstract
       when CrossRef does not return one.

Features:
    - Resumable: each entry is written to the .bib file as soon as it is
      processed, so if the script is interrupted (Ctrl+C, network drop, rate
      limit) you can run it again and it will skip DOIs already saved.
    - DOIs that fail (not found, network error after retries) are written to a
      "_failures.txt" file next to the output .bib file.
    - A delay between requests is applied to avoid overloading the APIs.

Usage:
    pip install requests
    python doi_to_bibtex_en.py dois.csv output.bib

Recommended: edit the EMAIL variable below with your real e-mail address.
CrossRef gives priority (faster, more stable responses) to clients that
identify themselves in the User-Agent header (the "polite pool").
"""

import csv
import re
import sys
import time
import unicodedata
from pathlib import Path

import requests

# ============================ CONFIGURATION ============================
EMAIL = "your-email@example.com"       # recommended by CrossRef (polite pool)
CROSSREF_API = "https://api.crossref.org/works/"
SEMANTIC_SCHOLAR_API = "https://api.semanticscholar.org/graph/v1/paper/DOI:"
REQUEST_DELAY = 0.3                     # seconds between requests
TIMEOUT = 20                            # seconds
MAX_RETRIES = 3

HEADERS = {"User-Agent": f"doi-to-bibtex-script/1.0 (mailto:{EMAIL})"}
# =======================================================================


def clean_abstract(raw_abstract):
    """Strip JATS XML tags from the abstract returned by CrossRef."""
    if not raw_abstract:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw_abstract)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def fetch_crossref(doi):
    """Fetch metadata for a DOI from CrossRef. Returns None if not found or on repeated failure."""
    url = f"{CROSSREF_API}{doi}"
    for attempt in range(MAX_RETRIES):
        try:
            response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
            if response.status_code == 200:
                return response.json().get("message", {})
            if response.status_code == 404:
                return None
            time.sleep(1.5 * (attempt + 1))
        except requests.RequestException:
            time.sleep(1.5 * (attempt + 1))
    return None


def fetch_semantic_scholar_abstract(doi):
    """Fallback: fetch only the abstract from Semantic Scholar."""
    url = f"{SEMANTIC_SCHOLAR_API}{doi}?fields=abstract"
    try:
        response = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        if response.status_code == 200:
            return response.json().get("abstract") or ""
    except requests.RequestException:
        pass
    return ""


def get_year(message):
    """Extract the publication year from a CrossRef message."""
    date_parts = (
        message.get("published-print", {}).get("date-parts")
        or message.get("published-online", {}).get("date-parts")
        or message.get("issued", {}).get("date-parts")
    )
    if date_parts and date_parts[0] and date_parts[0][0]:
        return str(date_parts[0][0])
    return ""


def make_cite_key(doi, message):
    """Build a BibTeX citation key from first author surname, year and DOI suffix."""
    authors = message.get("author", [])
    surname = authors[0].get("family", "Anon") if authors else "Anon"
    surname = unicodedata.normalize("NFKD", surname).encode("ascii", "ignore").decode("ascii")
    surname = re.sub(r"[^A-Za-z]", "", surname) or "Anon"

    year = get_year(message) or "nd"
    suffix = re.sub(r"[^A-Za-z0-9]", "", doi.split("/")[-1])[-8:]
    return f"{surname}{year}_{suffix}"


def escape_bibtex(text):
    """Escape characters that have special meaning in BibTeX/LaTeX."""
    if not text:
        return ""
    text = text.replace("\\", r"\textbackslash{}")
    text = text.replace("&", r"\&").replace("%", r"\%").replace("#", r"\#")
    text = text.replace("_", r"\_")
    return text


def get_bibtex_type(message):
    """Map a CrossRef work type to a BibTeX entry type."""
    type_mapping = {
        "journal-article": "article",
        "book-chapter": "incollection",
        "proceedings-article": "inproceedings",
        "posted-content": "misc",
        "book": "book",
        "monograph": "book",
        "report": "techreport",
        "dataset": "misc",
    }
    return type_mapping.get(message.get("type", ""), "article")


def build_bibtex_entry(doi, message, abstract):
    """Assemble a full BibTeX entry string from CrossRef metadata and an abstract."""
    entry_type = get_bibtex_type(message)
    cite_key = make_cite_key(doi, message)

    title = " ".join(message.get("title", [""]))
    container = " ".join(message.get("container-title", [])) if message.get("container-title") else ""
    volume = message.get("volume", "")
    issue = message.get("issue", "")
    pages = message.get("page", "")
    publisher = message.get("publisher", "")
    year = get_year(message)

    author_names = []
    for author in message.get("author", []):
        given_name = author.get("given", "")
        family_name = author.get("family", "")
        if family_name:
            author_names.append(f"{family_name}, {given_name}".strip(", "))
    authors_field = " and ".join(author_names)

    fields = {
        "title": escape_bibtex(title),
        "author": escape_bibtex(authors_field),
        "year": year,
        "doi": doi,
        "url": message.get("URL", f"https://doi.org/{doi}"),
    }

    if entry_type == "article":
        fields["journal"] = escape_bibtex(container)
    elif entry_type in ("incollection", "inproceedings"):
        fields["booktitle"] = escape_bibtex(container)
    if volume:
        fields["volume"] = volume
    if issue:
        fields["number"] = issue
    if pages:
        fields["pages"] = pages
    if publisher:
        fields["publisher"] = escape_bibtex(publisher)
    if abstract:
        fields["abstract"] = escape_bibtex(abstract)

    lines = [f"@{entry_type}{{{cite_key},"]
    for key, value in fields.items():
        if value:
            lines.append(f"  {key} = {{{value}}},")
    lines[-1] = lines[-1].rstrip(",")
    lines.append("}")
    return "\n".join(lines)


def load_doi_list(csv_path):
    """Read DOIs from the first column of a CSV file."""
    dois = []
    with open(csv_path, newline="", encoding="utf-8") as csv_file:
        for row in csv.reader(csv_file):
            if not row:
                continue
            doi = row[0].strip()
            if doi:
                dois.append(doi)
    return dois


def load_already_processed(bib_path):
    """Read DOIs already present in the output .bib file, so a run can be resumed."""
    processed = set()
    if Path(bib_path).exists():
        content = Path(bib_path).read_text(encoding="utf-8")
        for match in re.finditer(r"doi\s*=\s*\{([^}]+)\}", content):
            processed.add(match.group(1).strip())
    return processed


def main():
    if len(sys.argv) < 3:
        print("Usage: python doi_to_bibtex_en.py <dois.csv> <output.bib>")
        sys.exit(1)

    csv_path = sys.argv[1]
    bib_path = sys.argv[2]
    failures_path = str(Path(bib_path).with_suffix("")) + "_failures.txt"

    all_dois = load_doi_list(csv_path)
    already_processed = load_already_processed(bib_path)
    pending_dois = [doi for doi in all_dois if doi not in already_processed]

    print(f"Total DOIs in file: {len(all_dois)}")
    print(f"Already processed (resuming from a previous run): {len(already_processed)}")
    print(f"Remaining to fetch: {len(pending_dois)}\n")

    bib_file = open(bib_path, "a", encoding="utf-8")
    failures_file = open(failures_path, "a", encoding="utf-8")

    try:
        for index, doi in enumerate(pending_dois, 1):
            print(f"[{index}/{len(pending_dois)}] {doi} ...", end=" ", flush=True)
            message = fetch_crossref(doi)
            if message is None:
                print("FAILED (not found on CrossRef)")
                failures_file.write(doi + "\n")
                failures_file.flush()
                time.sleep(REQUEST_DELAY)
                continue

            abstract = clean_abstract(message.get("abstract", ""))
            if not abstract:
                abstract = fetch_semantic_scholar_abstract(doi)

            entry = build_bibtex_entry(doi, message, abstract)
            bib_file.write(entry + "\n\n")
            bib_file.flush()
            print("OK" + ("" if abstract else " (no abstract available)"))

            time.sleep(REQUEST_DELAY)
    except KeyboardInterrupt:
        print("\nInterrupted by user. Progress saved - run the script again to continue where it stopped.")
    finally:
        bib_file.close()
        failures_file.close()

    print(f"\nDone! Results saved to: {bib_path}")
    print(f"DOIs that failed (if any): {failures_path}")


if __name__ == "__main__":
    main()