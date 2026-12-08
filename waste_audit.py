"""
Smart Waste Segregation Audit
CSV-based project with external mapping, confidence labels,
weighted compliance, duplicate detection, and conflict detection.

Keep waste_mapping.json and waste_data.csv in the same folder.
Run: python waste_audit_updated.py
"""

import csv
import json
import os
from collections import defaultdict

INPUT_FILE = "waste_data.csv"
MAPPING_FILE = "waste_mapping.json"
OUTPUT_DIR = "output"

# A hazardous segregation error has five times the weight of
# an ordinary dry/recyclable segregation error.
HAZARDOUS_ERROR_WEIGHT = 5
NORMAL_ERROR_WEIGHT = 1


def normalize_text(value):
    """Convert a value to lowercase text and remove extra spaces."""
    return " ".join((value or "").strip().lower().split())


def load_mapping():
    """Load category synonyms, keywords, and priority from JSON."""
    with open(MAPPING_FILE, "r", encoding="utf-8") as file:
        mapping = json.load(file)

    if "categories" not in mapping or "priority" not in mapping:
        raise ValueError("Mapping file must contain 'categories' and 'priority'.")

    category_names = set(mapping["categories"])
    if set(mapping["priority"]) != category_names:
        raise ValueError("Priority must list every category exactly once.")

    return mapping


def normalize_category(value, mapping):
    """Convert a reported category or synonym to its standard category."""
    cleaned = normalize_text(value)

    for category, rules in mapping["categories"].items():
        synonyms = rules.get("synonyms", [])
        if cleaned == normalize_text(category):
            return category
        if any(cleaned == normalize_text(alias) for alias in synonyms):
            return category

    return None


def classify_waste(description, mapping):
    """
    Return (identified_category, confidence).
    Multiple matching categories are resolved by priority but labelled ambiguous.
    """
    text = normalize_text(description)

    if not text:
        return "Unknown", "unknown"

    matched_categories = []

    for category, rules in mapping["categories"].items():
        terms = rules.get("synonyms", []) + rules.get("keywords", [])

        if any(normalize_text(term) in text for term in terms if normalize_text(term)):
            matched_categories.append(category)

    if not matched_categories:
        return "Unknown", "unknown"

    priority = mapping["priority"]
    matched_categories.sort(key=lambda category: priority.index(category))

    selected_category = matched_categories[0]
    confidence = "confident" if len(matched_categories) == 1 else "ambiguous"

    return selected_category, confidence


def read_csv_file(filename):
    """Read household waste records from CSV and validate required columns."""
    with open(filename, "r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        required = {
            "household_id", "date", "item_description",
            "reported_category", "weight_kg"
        }

        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            missing = required - set(reader.fieldnames or [])
            raise ValueError(
                "CSV is missing required columns: " + ", ".join(sorted(missing))
            )

        return list(reader)


def safe_weight(value):
    """Convert weight to a non-negative number; invalid values become zero."""
    try:
        number = float(value)
        return number if number >= 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def audit_records(records, mapping):
    """Classify records, detect duplicates/conflicts, and calculate statistics."""
    audited = []
    seen_rows = set()
    household_date_weights = defaultdict(set)

    # First pass: identify different weights for the same household and date.
    for row in records:
        household = normalize_text(row.get("household_id", ""))
        date = normalize_text(row.get("date", ""))
        weight_text = normalize_text(row.get("weight_kg", ""))

        if household and date:
            household_date_weights[(household, date)].add(weight_text)

    household_stats = defaultdict(
        lambda: {
            "evaluated_weight": 0,
            "correct_weight": 0,
            "incorrect_weight": 0,
            "review": 0
        }
    )
    category_weights = defaultdict(float)
    category_counts = defaultdict(int)

    for row in records:
        household_id = (row.get("household_id") or "").strip()
        date = (row.get("date") or "").strip()
        description = (row.get("item_description") or "").strip()
        reported = (row.get("reported_category") or "").strip()
        raw_weight = (row.get("weight_kg") or "").strip()
        weight = safe_weight(raw_weight)

        # Identical input fields are duplicates.
        duplicate_key = (
            normalize_text(household_id),
            normalize_text(date),
            normalize_text(description),
            normalize_text(reported),
            normalize_text(raw_weight)
        )
        is_duplicate = duplicate_key in seen_rows
        seen_rows.add(duplicate_key)

        conflict_key = (normalize_text(household_id), normalize_text(date))
        is_conflict = (
            bool(household_id)
            and bool(date)
            and len(household_date_weights[conflict_key]) > 1
        )

        predicted, confidence = classify_waste(description, mapping)
        reported_standard = normalize_category(reported, mapping)

        flags = []

        if not household_id:
            flags.append("MISSING_HOUSEHOLD_ID")
        if is_duplicate:
            flags.append("DUPLICATE_ENTRY")
        if is_conflict:
            flags.append("WEIGHT_CONFLICT_SAME_HOUSEHOLD_DATE")
        if confidence == "ambiguous":
            flags.append("AMBIGUOUS_CLASSIFICATION")
        elif confidence == "unknown":
            flags.append("UNKNOWN_ITEM")

        if not reported:
            flags.append("MISSING_REPORTED_CATEGORY")
        elif reported_standard is None:
            flags.append("UNKNOWN_REPORTED_CATEGORY")

        if confidence == "confident" and reported_standard:
            segregation_status = (
                "Correct" if predicted == reported_standard else "Incorrect"
            )
            if segregation_status == "Incorrect":
                flags.append("INCORRECT_SEGREGATION")
        else:
            segregation_status = "Manual Review"

        flags_text = "; ".join(flags) if flags else "None"

        audited.append({
            "household_id": household_id,
            "date": date,
            "item_description": description,
            "reported_category": reported,
            "identified_category": predicted,
            "confidence": confidence,
            "weight_kg": f"{weight:.2f}",
            "segregation_status": segregation_status,
            "flags": flags_text
        })

        # Duplicate rows remain visible in audit_results.csv but do not
        # contribute a second time to totals or compliance.
        if is_duplicate:
            continue

        if confidence == "confident":
            category_weights[predicted] += weight
            category_counts[predicted] += 1

        if household_id:
            if confidence == "confident" and reported_standard:
                # Give an entry a higher scoring weight if either the
                # identified or reported category is Hazardous.
                scoring_weight = (
                    HAZARDOUS_ERROR_WEIGHT
                    if predicted == "Hazardous" or reported_standard == "Hazardous"
                    else NORMAL_ERROR_WEIGHT
                )

                household_stats[household_id]["evaluated_weight"] += scoring_weight

                if segregation_status == "Correct":
                    household_stats[household_id]["correct_weight"] += scoring_weight
                else:
                    household_stats[household_id]["incorrect_weight"] += scoring_weight
            else:
                household_stats[household_id]["review"] += 1

    return audited, household_stats, category_weights, category_counts


def write_csv(filename, fieldnames, rows):
    """Write rows to a CSV file."""
    with open(filename, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def generate_reports(audited, household_stats, category_weights, category_counts):
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    audit_fields = [
        "household_id", "date", "item_description", "reported_category",
        "identified_category", "confidence", "weight_kg",
        "segregation_status", "flags"
    ]
    write_csv(os.path.join(OUTPUT_DIR, "audit_results.csv"), audit_fields, audited)

    household_rows = []
    overall_evaluated_weight = 0
    overall_correct_weight = 0

    for household, stats in sorted(household_stats.items()):
        total_weight = stats["evaluated_weight"]
        correct_weight = stats["correct_weight"]
        compliance = (correct_weight / total_weight * 100) if total_weight else 0.0

        overall_evaluated_weight += total_weight
        overall_correct_weight += correct_weight

        household_rows.append({
            "household_id": household,
            "weighted_evaluated_score": total_weight,
            "weighted_correct_score": correct_weight,
            "weighted_incorrect_score": stats["incorrect_weight"],
            "manual_review_entries": stats["review"],
            "weighted_compliance_percent": f"{compliance:.2f}"
        })

    write_csv(
        os.path.join(OUTPUT_DIR, "household_compliance.csv"),
        [
            "household_id", "weighted_evaluated_score",
            "weighted_correct_score", "weighted_incorrect_score",
            "manual_review_entries", "weighted_compliance_percent"
        ],
        household_rows
    )

    category_rows = []
    for category in sorted(category_weights):
        category_rows.append({
            "category": category,
            "number_of_entries": category_counts[category],
            "total_weight_kg": f"{category_weights[category]:.2f}",
            "recyclable": "Yes" if category in {"Dry/Recyclable", "E-Waste"} else "No"
        })

    write_csv(
        os.path.join(OUTPUT_DIR, "category_totals.csv"),
        ["category", "number_of_entries", "total_weight_kg", "recyclable"],
        category_rows
    )

    total_classified_weight = sum(category_weights.values())
    recyclable_weight = sum(
        value for category, value in category_weights.items()
        if category in {"Dry/Recyclable", "E-Waste"}
    )
    flagged_count = sum(1 for row in audited if row["flags"] != "None")
    overall_compliance = (
        overall_correct_weight / overall_evaluated_weight * 100
        if overall_evaluated_weight else 0.0
    )

    with open(os.path.join(OUTPUT_DIR, "summary.txt"), "w", encoding="utf-8") as file:
        file.write("SMART WASTE SEGREGATION AUDIT SUMMARY\n")
        file.write("-------------------------------------\n")
        file.write(f"Total input entries: {len(audited)}\n")
        file.write(f"Entries flagged for attention: {flagged_count}\n")
        file.write(f"Classified waste weight: {total_classified_weight:.2f} kg\n")
        file.write(f"Recyclable material weight: {recyclable_weight:.2f} kg\n")
        file.write(f"Overall weighted compliance: {overall_compliance:.2f}%\n")
        file.write("\nScoring: hazardous-related mistakes have weight 5; other mistakes have weight 1.\n")
        file.write("Identical rows are flagged as duplicates and excluded from totals.\n")
        file.write("Different weights for the same household and date are flagged as conflicts.\n")
        file.write("Ambiguous and unknown classifications require manual review.\n")


def main():
    try:
        mapping = load_mapping()
        records = read_csv_file(INPUT_FILE)

        audited, household_stats, category_weights, category_counts = audit_records(
            records, mapping
        )
        generate_reports(audited, household_stats, category_weights, category_counts)

        print("Smart Waste Segregation Audit completed successfully!")
        print(f"Input records processed: {len(records)}")
        print(f"Output files are available in the '{OUTPUT_DIR}' folder.")
        print("1. audit_results.csv")
        print("2. household_compliance.csv")
        print("3. category_totals.csv")
        print("4. summary.txt")

    except FileNotFoundError as error:
        print("File not found:", error)
        print("Keep waste_data.csv and waste_mapping.json in the same folder as this program.")
    except (ValueError, json.JSONDecodeError) as error:
        print("Input or mapping error:", error)


if __name__ == "__main__":
    main()
