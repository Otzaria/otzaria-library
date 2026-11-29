"""Verify the optional author display records against their pinned factual source."""

import base64
import gzip
import hashlib
import io
import json
import re
import zipfile
from collections import defaultdict


def clean_display(text):
    # The source embeds formatting controls; punctuation remains significant.
    return " ".join(re.sub(r"[\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069]", "", text).split())


def read_source(archive_bytes, config):
    if hashlib.sha256(archive_bytes).hexdigest() != config["sha256"]:
        raise ValueError("Author display source SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        html = archive.read("index.html").decode("utf-8")
    packed = re.search(r'window\.OTZ_Z\s*=\s*"([A-Za-z0-9+/=\s]+)"', html)
    if not packed:
        raise ValueError("Author display source has no embedded data")
    # Decode data only: no plugin script, HTML or executable is run or imported.
    return json.loads(gzip.decompress(base64.b64decode(packed[1])))


def validate_display_details(mapping, valid_names, config, archive_bytes):
    if "displayDetails" not in mapping:
        return 0
    details = mapping["displayDetails"]
    if not isinstance(details, dict):
        raise ValueError("displayDetails must be an object")
    source = read_source(archive_bytes, config)
    groups = defaultdict(lambda: {"names": set(), "years": set(), "shortNames": set(), "unverified": False})
    keys_by_short_name = defaultdict(set)
    for entry in source["entries"]:
        index = entry.get("auKey")
        author = entry.get("author")
        if type(index) is not int or not 1 <= index <= len(source["tabs"]["auKey"]) or not isinstance(author, str):
            continue
        key = source["tabs"]["auKey"][index - 1]
        year = entry.get("years", "")
        if type(year) is int:
            if not 1 <= year <= len(source["tabs"]["years"]):
                raise ValueError(f"Invalid source year index: {year}")
            year = source["tabs"]["years"][year - 1]
        if not isinstance(year, str):
            raise ValueError("Invalid source year value")
        group = groups[key]
        group["names"].add(clean_display(author))
        if year:
            group["years"].add(clean_display(year))
        group["unverified"] |= bool(entry.get("yg")) or any(mark in author + year for mark in ("\u2062", "\u2063"))
        shelf = entry.get("ad")
        if type(shelf) is int and 0 <= shelf < len(source["authorShelves"]):
            short = clean_display(source["authorShelves"][shelf]["n"])
            group["shortNames"].add(short)
            keys_by_short_name[short].add(key)

    exceptions = config.get("reviewedCanonicalNames", {})
    ids_by_key = defaultdict(set)
    for name, record in details.items():
        if name not in valid_names:
            raise ValueError(f"Unknown catalog display author: {name!r}")
        if not isinstance(record, dict) or not isinstance(record.get("fullName"), str) or not isinstance(record.get("sourceKey"), str):
            raise ValueError(f"Incomplete author display record: {name!r}")
        if set(record) - {"fullName", "years", "sourceKey"}:
            raise ValueError(f"Unexpected display field: {name!r}")
        key = record["sourceKey"]
        group = groups.get(key)
        if group is None or group["unverified"]:
            raise ValueError(f"Missing or unverified source person: {name!r}")
        if group["names"] != {record["fullName"]} or len(group["years"]) > 1:
            raise ValueError(f"Conflicting source record: {name!r}")
        expected_years = next(iter(group["years"]), None)
        if record.get("years") != expected_years:
            raise ValueError(f"Source years differ: {name!r}")
        if name in exceptions:
            reviewed = exceptions[name]
            if reviewed["sourceKey"] != key or mapping["authors"].get(name) != reviewed["biographyId"] or reviewed["sourceShortAuthor"] not in group["shortNames"]:
                raise ValueError(f"Reviewed canonical identity changed: {name!r}")
        elif name not in group["shortNames"] or keys_by_short_name[name] != {key}:
            # Book titles and similar spellings never establish a person's identity.
            raise ValueError(f"No unambiguous exact author name: {name!r}")
        if name in config.get("excluded", {}):
            raise ValueError(f"Excluded author record was reintroduced: {name!r}")
        if name in mapping["authors"]:
            ids_by_key[key].add(mapping["authors"][name])
    if any(len(ids) > 1 for ids in ids_by_key.values()):
        raise ValueError("A source person maps to different biography IDs")
    return len(details)
