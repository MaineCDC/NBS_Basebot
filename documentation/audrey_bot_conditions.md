# Audrey Bot: Review Conditions and Actions

This document describes the behavior implemented in [`audrey_bot.py`](../audrey_files/audrey_bot.py), with navigation and NBS helper methods in [`audrey.py`](../audrey_files/audrey.py). It is a code-behavior reference, not clinical guidance. Rules below reflect the current implementation, including quirks noted at the end.

## 1. Queue and Case Selection

1. Audrey opens **Documents Requiring Review** and clears the existing queue filters.
2. It filters document type to `L`, then selects descriptions containing any of: `HCV`, `Hep`, `HEP`, `HAV`, `HBV`, `Alanine`, or `ALT`.
3. It sorts by submission date oldest first and processes the first Local ID it has not already reviewed during this run.
4. A run stops at `MAX_CASES_PER_PASS` (default `500`). It saves an activity workbook every `SAVE_EVERY_CASES` cases (default `10`) and once again at the end.

If the queue is empty, the filter UI cannot be used, or a case page cannot be opened, Audrey stops or skips that case rather than applying a clinical action.

## 2. Early Case Skips and Holds

Before interpreting a result, Audrey applies these guards:

| Condition in the record | Current behavior |
| --- | --- |
| Patient name contains any digit or the text `SRC` | Treats it as a source patient and skips it. The `SRC` check is case-sensitive. |
| Patient name, date of birth, or sex is missing/unreadable | Returns to the home page and skips the lab. |
| A hepatitis investigation exists but its Start Date cannot be parsed | Logs “No start date for investigation” and skips the lab. |
| Patient is younger than 1,095 days on the lab date | Skips for Field Epi/perinatal review and adds the lab ID to the below-36-months summary list. |
| A lab has no collection date and its Date Received is in the current calendar year | Logs “No date collected for lab report” and skips it. |
| More than one resulted test remains after limited duplicate-test cleanup | Skips as “more than one test in ELR.” |
| No corresponding lab row/event can be identified | Skips the lab. |

For the under-36-month check, Audrey uses `lab_date - date_of_birth < 1095 days`; it does not calculate calendar months. Collection date is preferred, with report date used only when collection date parsing raises a `ValueError`.

## 3. Test Identification and Result Preparation

Audrey removes blank resulted-test names and rows whose name contains `Message`. It classifies the remaining test name using text matching:

- Condition: Hepatitis C (`HCV`, `Hepatitis C`, `Hep C`), Hepatitis B (`HBV`, `Hepatitis B`), generic Hepatitis (`ALT`, `Alanine`), otherwise Hepatitis A.
- Type: Antibody, Antigen, RNA, DNA, Genotype, or Alanine (ALT), based on matching terms in the test name.
- With exactly two resulted tests, it tries to retain a single relevant Hep B antigen/antibody/DNA test or Hep C RNA/antibody test. If it cannot reduce the result table to one row, the case is skipped.

Before the condition-specific rules, a result containing `Presumptive` in Text Result or a “test not performed” phrase is marked reviewed.

## 4. Conditions Flowchart

This is an overview of the condition branches. The disease-specific sections below remain the detailed reference. Some branches immediately skip or hold a lab; the shared open-investigation and possible-merge checks apply to cases that continue to the common action stage.

```mermaid
flowchart TD
  A[Select oldest unreviewed hepatitis-related lab] --> B{Required patient data present?}
  B -->|No| X[Skip lab]
  B -->|Yes| C{Source patient name?}
  C -->|Digit or SRC| X
  C -->|No| D{Under 36 months?}
  D -->|Yes| H[Hold for Field Epi / perinatal review]
  D -->|No| E{Investigation start date invalid?}
  E -->|Yes| X
  E -->|No| F{Current-year received date but no collection date?}
  F -->|Yes| X
  F -->|No| G[Identify and clean resulted tests]
  G --> I{Exactly one usable test?}
  I -->|No| X
  I -->|Yes| J{Presumptive or test not performed?}
  J -->|Yes| R[Mark reviewed]
  J -->|No| K{Classified test condition}

  K -->|Hepatitis A| HA{Antibody test?}
  HA -->|No| X
  HA -->|Yes| HA1{IgM positive-like result?}
  HA1 -->|Yes| H
  HA1 -->|No| R

  K -->|Hepatitis B| HB{Negative-like result or neutralization pending?}
  HB -->|Yes| R
  HB -->|No| HB1{Perinatal investigation exists?}
  HB1 -->|Yes| H
  HB1 -->|No| HB2{Existing acute/chronic investigation?}
  HB2 -->|No| HB3{Test type}
  HB3 -->|Non-equivocal IgM antibody| H
  HB3 -->|Other antibody / equivocal IgM| R
  HB3 -->|Antigen, DNA, RNA| HB4{Recent IgM / ALT evidence}
  HB4 -->|Positive IgM or ALT > 200| H
  HB4 -->|Negative IgM, ALT <= 200, or no ALT| H
  HB2 -->|Yes| HB5{Status, test type, and elapsed time}
  HB5 -->|Confirmed chronic| R
  HB5 -->|Probable; update criteria met| U[Update investigation status]
  HB5 -->|Acute within 183 days| Q[Associate lab]
  HB5 -->|Acute at least 183 days; no chronic investigation| H
  HB5 -->|Other existing-investigation case| R

  K -->|Hepatitis C antibody| HCAB{Text result is See Below?}
  HCAB -->|Yes| X
  HCAB -->|No| HCAB1{Positive-like / threshold-style result?}
  HCAB1 -->|No| R
  HCAB1 -->|Yes| HCAB2{Prior positive RNA/genotype?}
  HCAB2 -->|Yes| X
  HCAB2 -->|No| HCAB3{Qualifying recent negative RNA or existing investigation?}
  HCAB3 -->|Yes| R
  HCAB3 -->|No| HCAB4{ALT <= 200 and no negative HCV lab in prior year?}
  HCAB4 -->|Yes| N[Create chronic HCV investigation]
  HCAB4 -->|No; ALT > 200 or recent negative lab| H
  HCAB4 -->|No ALT available| N

  K -->|Hepatitis C RNA / DNA / genotype| HCR{Negative-like result?}
  HCR -->|Yes| HCR1{Qualifying recent probable investigation, antibody history, and RNA?}
  HCR1 -->|Yes| U0[Update investigation to Not a Case]
  HCR1 -->|No| R
  HCR -->|No; positive-like result| HCR2{Existing investigation status and age}
  HCR2 -->|Confirmed chronic, or confirmed acute under 365 days| R
  HCR2 -->|Probable chronic, or probable acute under 365 days| U
  HCR2 -->|Acute at least 365 days old| N
  HCR2 -->|No applicable investigation; ALT <= 200 and no recent negative| N
  HCR2 -->|ALT > 200 or recent negative HCV lab| H
  HCR2 -->|No ALT and no applicable investigation| N

  K -->|ALT| ALT{Result parsed?}
  ALT -->|No| X
  ALT -->|Yes; <= 200| R
  ALT -->|Yes; > 200| ALT1{Recent acute/chronic investigation?}
  ALT1 -->|No, or more than 92 days old| R
  ALT1 -->|Acute investigation| R
  ALT1 -->|Open chronic investigation| Q
  ALT1 -->|Closed chronic HCV or HBV| Q

  R --> S{Open investigation matching condition?}
  N --> S
  U --> S
  U0 --> S
  Q --> S
  S -->|Yes| O[Force association; cancel review/create/update flags]
  S -->|No| M{Possible duplicate patient profiles?}
  O --> M
  M -->|Yes| X
  M -->|No| V{Association override set?}
  V -->|Yes| Q1[Associate lab with investigation]
  V -->|No| T{Requested action}
  T -->|Mark reviewed| R1[Mark lab reviewed]
  T -->|Create investigation| T1{HCV female age 14-49?}
  T1 -->|Yes| H
  T1 -->|No| T2{Address contains ME?}
  T2 -->|No| X
  T2 -->|Yes| N1[Create and close investigation]
  T -->|Update status or type| U1[Update existing investigation]
  T -->|Associate| Q1
```

## 5. Hepatitis A Rules

These rules apply to tests classified as Hepatitis A:

| Test/result condition | Current behavior |
| --- | --- |
| Antibody test that is not IgM | Mark reviewed. |
| IgM antibody with a negative-like result (`Neg`, `See Below`, `Undetected`, `Non-Reactive`, `Not Detected`, etc.) | Mark reviewed. |
| IgM antibody with a positive-like result (`Positive`, `Reactive`, `Detected`, etc.) | Leave for Field Epi follow-up; skip automated investigation creation. |
| Other antibody result | Mark reviewed. |
| Non-antibody test | Skip as Hepatitis A. |

## 6. Hepatitis C Antibody Rules

For an antibody result, Audrey looks at the result text, past HCV RNA/genotype results, recent negative hepatitis C labs, ALT, and existing investigations.

- If the current result is not interpreted as positive-like/threshold-style, mark it reviewed.
- For a positive-like or threshold-style result, Audrey examines prior HCV RNA/genotype results on or after the current lab date. A negative RNA/genotype in the current MMWR year, or an existing acute/chronic investigation with a probable, confirmed, or not-a-case classification, leads to marking the lab reviewed.
- A prior positive RNA/genotype causes the lab to be skipped because the code assumes an investigation should already exist.
- If there is no prior positive RNA/genotype:
  - With an ALT result at or below `200` and no negative hepatitis C lab in the prior year, create a chronic Hepatitis C investigation.
  - With ALT above `200`, or with a negative hepatitis C lab in the prior year, route it to Field Epi as an acute investigation.
  - With no ALT result, create a chronic Hepatitis C investigation.
- A Text Result of `See Below` overrides the branch: skip as an ambiguous result and do not mark reviewed.

## 7. Hepatitis C RNA, DNA, and Genotype Rules

Audrey treats positive numeric values greater than zero and positive-like text as positive results. It recognizes negative-like results including `Undetected`, `Negative`, `Unable`, `Not Detected`, `Below threshold`, and a matching HCV RNA comment.

### Negative-like result

- If there is an existing probable acute or chronic HCV investigation, an HCV antibody appears in the lab history, the current result is RNA, and the investigation date is in the current MMWR year, set the investigation to **Not a Case** and associate the lab.
- Otherwise, mark reviewed.

### Positive-like result

- Existing confirmed chronic investigation: mark reviewed.
- Existing probable chronic investigation: update its case status to confirmed.
- Existing confirmed acute investigation less than 365 days old: mark reviewed.
- Existing confirmed acute investigation at least 365 days old: create a chronic HCV investigation.
- Existing probable acute investigation less than 365 days old: update its case status to confirmed.
- Existing probable acute investigation at least 365 days old: create a chronic HCV investigation.
- No applicable existing investigation:
  - ALT at or below `200` and no negative HCV result in the prior year: create a chronic HCV investigation.
  - ALT above `200` or a negative HCV result in the prior year: route to Field Epi for acute-investigation follow-up.
  - No ALT result: create a chronic HCV investigation.

Perinatal investigation checks also exist in this branch and may leave the lab for an epidemiologist or mark it reviewed. See the implementation for the exact existing-investigation conditions; some of those checks are affected by the issues listed below.

## 8. Hepatitis B Rules

- If an existing Hepatitis B investigation is perinatal, leave the lab for Field Epi follow-up.
- A result recognized as negative-like (for example `Not Detected`, `Below threshold`, `Unable`, `Undetected`, `Negative`, `Non-reactive`, or `Neg`) is marked reviewed.
- An antigen result with the comment `To be confirmed by Neutralization Assay` is also marked reviewed.
- With no existing acute or chronic investigation:
  - A core IgG/IgM antibody panel, non-IgM antibody, or equivocal IgM result is marked reviewed.
  - A non-equivocal IgM antibody is routed to Field Epi as an acute investigation.
  - For antigen, DNA, or RNA, Audrey checks Hepatitis B IgM results from roughly the prior six months. Positive IgM routes to acute follow-up; negative IgM routes to chronic follow-up. If no IgM result exists, ALT at or below `200` routes to chronic follow-up, ALT above `200` routes to acute follow-up, and no ALT routes to chronic follow-up.
- With existing investigations:
  - Confirmed chronic investigation: mark reviewed.
  - Probable chronic investigation: antigen at least 183 days after the investigation prompts a status update; antigen sooner is marked reviewed; DNA/RNA prompts a status update.
  - Confirmed acute investigation: within 183 days, associate the lab; at or beyond 183 days with no chronic investigation, route to Field Epi for chronic follow-up.
  - Probable acute investigation: within 183 days, update status; at or beyond 183 days with no chronic investigation, route to Field Epi for chronic follow-up.
  - Antibody results with an existing acute investigation are generally marked reviewed. A recent IgM result with a probable chronic investigation may instead request an investigation-type change to acute.

## 9. ALT Rules

For a standalone Alanine/ALT ELR, Audrey parses Numeric Result first, then Text Result.

- Unparseable result: skip.
- Result at or below `200`: mark reviewed.
- Result above `200` with no existing acute/chronic investigation: mark reviewed.
- Result above `200` with an investigation more than 92 days old: mark reviewed.
- Result above `200` within 92 days:
  - Existing acute investigation: mark reviewed.
  - Open chronic investigation: associate the lab and queue it for ALT manual review.
  - Closed chronic Hepatitis C investigation: associate the lab, queue manual review, and set the condition variable to acute Hepatitis C.
  - Closed chronic Hepatitis B investigation: queue it for ALT manual review.

## 10. Shared Actions After Interpretation

After the disease-specific rules, Audrey applies these shared decisions:

- If any open investigation has a Condition containing the classified test condition, it forces association with an investigation and clears the mark-reviewed, create-investigation, update-status, and update-investigation-type flags.
- It checks the patient database for possible duplicate profiles using date of birth, name/address matching, and parent UIDs. Two or more matching parent UIDs cause the lab to be skipped and the possible merge to be recorded.
- When creating an investigation, it first routes Hepatitis C patients whose age is between 5,113 and 18,263 days inclusive to Field Epi (the source comment describes this as female patients age 14-49). It then requires the displayed address text to contain `ME`; otherwise the lab is skipped as out of state.
- New investigations are populated and submitted as closed. Non-antibody tests are set to Confirmed; antibody tests are set to Probable. Lab dates/results and ALT/genotype details are entered when available.
- Status updates change the existing investigation to Confirmed, except the HCV negative-RNA path changes it to Not a Case. The lab is then associated.
- Association selects investigations whose Condition contains the test condition and submits the lab association.

## 11. Run Reports and Notifications

At completion Audrey sends a daily completion email and saves `Hepatitis_bot_activity_<date>.xlsx`, with one row per reviewed Local ID and the actions logged for that lab. A manual-review summary email can include IDs for Hepatitis assignments, female HCV referrals, caseless referrals, perinatal cases, patients under 36 months, missing collection dates, ALT review, and multiple investigations.

## 12. Implementation Notes to Verify

These are observable code details, not assumptions about intended policy:

- The global under-36-month check skips every such patient before the later disease-specific perinatal logic can run.
- The open-investigation association rule runs after the disease-specific rules and clears several earlier decisions. In practice, an open matching investigation can replace a mark-reviewed or create/update decision with association.
- In the Hepatitis C antibody branch, `len(existing_investigations) is None` cannot be true because `len()` returns an integer. The adjacent perinatal handling condition therefore does not work as its expression suggests.
- The Hepatitis C RNA perinatal branch checks `len(perinatal_inv) > 1` before entering logic that later checks whether its length is exactly one; that inner one-investigation path is unreachable.
- The possible-merge check builds a set of addresses from all records with the same DOB, then matches records whose address belongs to that set. This can make the address-based match broader than a comparison to the current patient's address.
- Merge and missing-investigation-start-date IDs can trigger the final notification block, but their text is assigned to `body` rather than appended to `email_body`; the final email sends only when `email_body` is non-empty.
- The missing-start-date ID list is initialized inside the per-case loop, so it is reset as the next case begins and does not reliably retain all such IDs from the run.
- `caseless_assign_ids` is included in the notification checks, but this file does not append an ID to that list in the decision branches shown.
- Matching is largely substring- and case-sensitive, so changes in laboratory naming/result wording can affect classification. The rules should be reviewed whenever test labels or NBS fields change.
