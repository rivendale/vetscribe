"""Offline reference catalog of common 38 CFR Part 4 diagnostic codes and criteria.

All summaries are derived from public 38 CFR Part 4 regulations for local self-help
evidence mapping and VSO preparation. Always verify exact current regulatory text at
https://www.ecfr.gov/current/title-38/chapter-I/part-4 with an accredited VSO.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Prefix negation phrases scoped to the current clause (after curly-apostrophe normalization).
_TX_FAIL = (
    r"(?:help(?:s|ed|ing)?|reliev(?:e|es|ed|ing)|improv(?:e|es|ed|ing)|"
    r"control(?:s|led|ling)?|resolv(?:e|es|ed|ing)|stop(?:s|ped|ping)?|"
    r"respond(?:s|ed|ing)?|responsive|chang(?:e|es|ed|ing)|"
    r"work(?:s|ed|ing)?|eas(?:e|es|ed|ing)|reduc(?:e|es|ed|ing))"
)

_PREFIX_NEGATION_RE = re.compile(
    r"\b(?:"
    r"denies|denied|deny|"
    r"no\s+(?:history|evidence|signs?|reports?|indication)\s+of|"
    r"no\s+longer\s+(?:has|have|having|reports?|endorses?|experiences?|experiencing)|"
    r"negative\s+for|"
    r"never\s+(?:had|has|have|reported|reports?|endorsed|endorses?|experienced|experiences?)|"
    r"rules?\s+out|ruled\s+out|"
    r"free\s+of|"
    r"without(?!\s+warning\b)|"
    r"absent(?!\s+from\b)|"
    rf"(?:does|do|did|is|are|was|were|has|have|had)\s+not\b(?!\s+{_TX_FAIL}\b)|"
    rf"(?:doesn|don|didn|isn|aren|wasn|weren|hasn|haven|hadn)'t\b(?!\s+{_TX_FAIL}\b)|"
    r"not\s+(?:reporting|endorsing|experiencing|having|present|reported|endorsed)|"
    r"no\b(?=\s*(?:$|(?!(?:improvement|relief|change|longer|response|effect|better)\b)[a-z]))"
    r")\b",
    re.IGNORECASE,
)

# Contrast conjunctions ALWAYS break negation scope.
_CONTRAST_CONJ_RE = re.compile(
    r"\b(?:but|however|although|except|yet|though)\b",
    re.IGNORECASE,
)
_REPORTING_VERB_RE = re.compile(
    r"\b(?:reports?|endorses?|admits?|presents?\s+with|experiences?|complains?\s+of)\b",
    re.IGNORECASE,
)
# Only suppress a reporting-verb break when a negation DIRECTLY governs that verb.
_DIRECT_GOV_RE = re.compile(
    r"(?:\b(?:denies|denied|deny|never|no(?:\s+longer)?|not|without|doesn't|don't|didn't)\s+"
    r"(?:(?:(?:that\s+)?(?:he|she|they|(?:the\s+)?(?:veteran|patient))|ever|currently)\s+)?"
    r"(?:(?:reports?|endorses?|admits?|experiences?)\s+(?:or|nor)\s+)*"
    r"|\bno\s+reports?\s+of\s*)$",
    re.IGNORECASE,
)
_TRAILING_SEP_NEG_RE = re.compile(
    r"^\s*(?:[:=\-–—]\s*)(?:no\b(?!\s+(?:improvement|relief|change|longer|response|effect|better)\b)|"
    r"never\b(?!\s+(?:goes\s+away|stops|improves|resolves|lets\s+up)\b)|"
    r"0\b|none\b|negative\b|denied\b|absent\b|n/a\b|false\b|not\s+(?:present|reported|endorsed)\b|ruled\s+out\b)",
    re.IGNORECASE,
)
_TRAILING_VERB_NEG_RE = re.compile(
    r"^\s+(?:(?:is|are|was|were)\s+)?(?:denied|absent|negative|ruled\s+out|not\s+(?:present|reported|endorsed))\b",
    re.IGNORECASE,
)
_LIST_HEADER_RE = re.compile(r"^\s*(?:[-*•+]|\d+[.)]|[A-Za-z][A-Za-z0-9 /&()-]{1,38}:)")
_NEGATING_HEADER_RE = re.compile(
    r"^\s*(?:denies|denied|negative\s+for|no\s+history\s+of|no\s+signs?\s+of|without|ruled\s+out|absent|no)\b.*:\s*$",
    re.IGNORECASE,
)
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•+]|\d+[.)])\s+(.+)$")
_NEGATED_LEAD_LINE_RE = re.compile(r"^\s*(?:no|denies|denied|negative\s+for|without)\b", re.IGNORECASE)
_INCOMPLETE_WRAP_END_RE = re.compile(r"(?:,|;|and|or|of|for|with|that|he|she|they|denies|denied|reports|endorses|has|have|had)\s*$", re.IGNORECASE)


def _normalize_text(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'")


@dataclass(frozen=True)
class CfrTier:
    pct: int
    summary: str
    indicators: tuple[str, ...]


@dataclass(frozen=True)
class CfrConditionSpec:
    dc_code: str
    title: str
    cfr_section: str
    category: str
    dbq_name: str
    anchors: tuple[str, ...]  # Whole-word (+ optional plural) by default; trailing '*' allows prefix stem match.
    tiers: tuple[CfrTier, ...]
    secondary_prompts: tuple[str, ...] = ()
    evidence_tips: tuple[str, ...] = ()


PART4_CATALOG: tuple[CfrConditionSpec, ...] = (
    CfrConditionSpec(
        dc_code="9411",
        title="PTSD / Mental Disorders (General Rating Formula)",
        cfr_section="38 CFR § 4.130",
        category="Mental Health",
        dbq_name="DBQ Post Traumatic Stress Disorder (PTSD) / Mental Disorders",
        anchors=(
            "ptsd", "panic", "anxiety", "depress*", "nightmare", "flashback",
            "hypervigil*", "suicid*", "hallucinat*", "delusion", "mental health",
            "psychiatric", "sleep impairment",
        ),
        tiers=(
            CfrTier(0, "Diagnosed condition; symptoms not severe enough to interfere with occupational/social functioning or require continuous medication.", ("diagnosed",)),
            CfrTier(10, "Mild or transient symptoms decreasing work efficiency only during significant stress, or controlled by continuous medication.", ("mild symptoms", "transient symptoms", "controlled by medication")),
            CfrTier(30, "Occasional decrease in work efficiency and intermittent periods of inability to perform occupational tasks; generally functioning satisfactorily.", ("depressed mood", "anxiety", "suspiciousness", "panic attack", "weekly panic", "chronic sleep impairment", "mild memory loss", "insomnia", "nightmare", "hypervigilance")),
            CfrTier(50, "Reduced reliability and productivity.", ("flattened affect", "circumstantial", "panic attacks more than once a week", "more than one panic attack per week", "complex commands", "short- and long-term memory", "impaired judgment", "impaired abstract thinking", "disturbances of motivation and mood", "difficulty in establishing and maintaining effective work and social relationships", "irritability", "flashback")),
            CfrTier(70, "Deficiencies in most areas (work, school, family relations, judgment, thinking, or mood).", ("suicidal ideation", "obsessional rituals", "illogical", "near-continuous panic", "near-continuous depression", "impaired impulse control", "spatial disorientation", "neglect of personal appearance", "neglect of hygiene", "poor hygiene", "difficulty adapting to stressful circumstances", "inability to establish and maintain effective relationships", "angry outbursts", "homicidal ideation", "unprovoked irritability")),
            CfrTier(100, "Total occupational and social impairment.", ("gross impairment in thought processes", "hallucination", "delusion", "grossly inappropriate behavior", "persistent danger of hurting self or others", "inability to perform activities of daily living", "unable to perform activities of daily living", "disorientation to time or place", "memory loss for names of close relatives")),
        ),
        secondary_prompts=(
            "Sleep apnea (DC 6847) — often evaluated with nexus letter when worsened by weight gain/medications/PTSD hyperarousal.",
            "Migraines (DC 8100) — tension/stress-triggered headaches secondary to PTSD/anxiety.",
            "GERD (DC 7206) or IBS (DC 7319) — gut-brain/medication-related secondary conditions.",
        ),
        evidence_tips=(
            "Track frequency of panic attacks, missed work days, irritability episodes, hygiene lapses, and relationship conflicts in dated entries.",
            "Include lay/buddy statements from spouse, family, or coworkers describing observable changes.",
        ),
    ),
    CfrConditionSpec(
        dc_code="9434",
        title="Major Depressive Disorder / Persistent Depressive Disorder",
        cfr_section="38 CFR § 4.130",
        category="Mental Health",
        dbq_name="DBQ Mental Disorders (other than PTSD and Eating Disorders)",
        anchors=("depression", "depressed", "mdd", "depressive", "hopeless", "suicid*", "antidepressant"),
        tiers=(
            CfrTier(0, "Diagnosed condition; symptoms not severe enough to interfere with occupational/social functioning or require continuous medication.", ("diagnosed",)),
            CfrTier(10, "Mild or transient symptoms decreasing work efficiency only during significant stress, or controlled by continuous medication.", ("mild symptoms", "transient symptoms", "controlled by medication")),
            CfrTier(30, "Occasional decrease in work efficiency; chronic sleep impairment, depressed mood, anxiety.", ("depressed mood", "hopeless", "sleep impairment")),
            CfrTier(50, "Reduced reliability and productivity; motivation/mood disturbances, relationship difficulty.", ("difficulty getting out of bed", "disturbances of motivation", "impaired motivation", "loss of motivation", "socially withdrawn", "strained relationship", "difficulty maintaining relationships")),
            CfrTier(70, "Deficiencies in most areas; suicidal ideation, near-continuous depression, hygiene neglect, impulse control.", ("suicidal ideation", "near-continuous depression", "neglect of hygiene", "poor hygiene", "isolated from family")),
            CfrTier(100, "Total occupational and social impairment.", ("total occupational", "inability to perform activities of daily living", "unable to perform activities of daily living", "hallucination", "delusion", "danger of hurting self")),
        ),
        secondary_prompts=(
            "Chronic pain conditions (spine, knee, shoulder) often cause secondary depression (38 CFR § 3.310).",
        ),
        evidence_tips=(
            "Remember § 4.14 anti-pyramiding: VA combines all mental health diagnoses into a single § 4.130 evaluation.",
        ),
    ),
    CfrConditionSpec(
        dc_code="5237",
        title="Lumbosacral / Cervical Strain & Degenerative Disc Disease",
        cfr_section="38 CFR § 4.71a (incl. § 4.40 / § 4.45 / § 4.59)",
        category="Musculoskeletal",
        dbq_name="DBQ Back (Thoracolumbar Spine) Conditions / Neck (Cervical Spine)",
        anchors=("back", "spine", "lumbar", "thoracolumbar", "cervical", "neck", "disc", "ivds", "vertebra*"),
        tiers=(
            CfrTier(10, "Thoracolumbar flexion > 60° to 85°, cervical flexion > 30° to 40°, muscle spasm/guarding without abnormal gait/contour, or painful motion (§ 4.59).", ("back pain", "neck pain", "stiffness", "painful motion", "flare-up", "muscle spasm", "guarding")),
            CfrTier(20, "Thoracolumbar flexion > 30° to 60°, cervical flexion > 15° to 30°, or muscle spasm/guarding severe enough to cause abnormal gait or abnormal spinal contour.", ("abnormal gait", "abnormal spinal contour", "limping due to back", "spasm altering gait", "cannot bend")),
            CfrTier(30, "Cervical flexion 15° or less, or favorable ankylosis of the entire cervical spine.", ("cervical ankylosis", "favorable ankylosis of the entire cervical", "15 degrees neck", "cannot turn head")),
            CfrTier(40, "Thoracolumbar flexion 30° or less, favorable ankylosis of the entire thoracolumbar spine, or unfavorable ankylosis of the entire cervical spine (IVDS DC 5243 uses prescribed bed rest weeks/year).", ("thoracolumbar 30 degrees", "favorable ankylosis of the entire thoracolumbar", "unfavorable ankylosis of the entire cervical", "unable to bend back")),
            CfrTier(50, "Unfavorable ankylosis of the entire thoracolumbar spine.", ("unfavorable ankylosis of the entire thoracolumbar",)),
            CfrTier(100, "Unfavorable ankylosis of the entire spine.", ("entire spine ankylosis",)),
        ),
        secondary_prompts=(
            "Sciatica / Lumbar Radiculopathy (DC 8520) — radiating pain, numbness, or tingling down legs (bilateral eligible under § 4.26).",
            "Secondary depression/anxiety (DC 9434) from chronic pain and lost mobility.",
        ),
        evidence_tips=(
            "During a C&P exam, clearly tell the examiner where pain starts and how it limits your functional motion (DeLuca/Mitchell factors: functional loss during flare-ups).",
            "For IVDS (DC 5243), log total weeks per year of physician-prescribed bed rest (1 wk=10%, 2 wk=20%, 4 wk=40%, 6 wk=60%).",
        ),
    ),
    CfrConditionSpec(
        dc_code="5260",
        title="Knee Limitation of Flexion",
        cfr_section="38 CFR § 4.71a",
        category="Musculoskeletal",
        dbq_name="DBQ Knee and Lower Leg Conditions",
        anchors=("knee", "patella", "meniscus"),
        tiers=(
            CfrTier(10, "Flexion limited to 45° or painful motion (§ 4.59).", ("knee pain", "painful motion", "clicking", "stiff knee")),
            CfrTier(20, "Flexion limited to 30° (note: frequent knee locking with effusion is evaluated separately under DC 5258 at 20%).", ("flexion 30 degrees", "flexion limited to 30", "cannot bend knee", "swelling")),
            CfrTier(30, "Flexion limited to 15° (note: knee extension loss is rated separately under DC 5261).", ("flexion 15 degrees", "flexion limited to 15")),
        ),
        secondary_prompts=(
            "Separate rating possible for knee instability / subluxation (DC 5257) if ligament tear/brace is documented, or meniscal locking (DC 5258).",
            "Contralateral (opposite) knee or hip/back condition from overcompensation (bilateral factor § 4.26).",
        ),
        evidence_tips=(
            "Specify LEFT vs RIGHT clearly in notes so § 4.26 bilateral factor is calculated properly.",
        ),
    ),
    CfrConditionSpec(
        dc_code="5257",
        title="Knee Recurrent Subluxation or Lateral / Patellar Instability (Eff. Feb 7, 2021)",
        cfr_section="38 CFR § 4.71a",
        category="Musculoskeletal",
        dbq_name="DBQ Knee and Lower Leg Conditions",
        anchors=("knee", "patella", "patellar", "acl", "mcl", "lcl"),
        tiers=(
            CfrTier(
                10,
                "Sprain, incomplete ligament tear, or complete ligament tear (repaired, unrepaired, or failed repair) with persistent instability and NO prescription for bracing or assistive devices; OR patellar instability (with or without prior surgical repair) without prescribed bracing/assistive device (eff. Feb 7, 2021).",
                ("persistent instability", "buckling", "gives out", "recurrent subluxation", "patellar instability"),
            ),
            CfrTier(
                20,
                "Sprain, incomplete tear, or repaired complete tear with persistent instability and prescribed bracing AND/OR assistive device; OR unrepaired/failed-repair complete tear with EITHER prescribed brace OR assistive device; OR patellar instability AFTER surgical repair with prescribed brace or assistive device (eff. Feb 7, 2021).",
                ("prescribed knee brace", "knee brace", "assistive device", "subluxation with brace", "patellar instability with brace", "repaired complete tear with brace", "repaired complete tear with prescribed"),
            ),
            CfrTier(
                30,
                "Unrepaired or failed repair of a COMPLETE ligament tear causing persistent instability requiring BOTH prescribed bracing AND assistive device (cane/crutch/walker); OR patellar instability post-surgical repair with persistent instability requiring both prescribed brace and cane/walker (eff. Feb 7, 2021).",
                (
                    "unrepaired complete tear with brace and cane",
                    "unrepaired complete tear with brace and crutch",
                    "unrepaired complete tear with brace and crutches",
                    "unrepaired complete tear with brace and walker",
                    "unrepaired complete tear with prescribed knee brace and cane",
                    "unrepaired complete tear with prescribed knee brace and crutch",
                    "unrepaired complete tear with prescribed knee brace and crutches",
                    "unrepaired complete tear with prescribed knee brace and walker",
                    "failed repair with brace and cane",
                    "failed repair with brace and crutch",
                    "failed repair with brace and crutches",
                    "failed repair with brace and walker",
                    "failed repair with prescribed knee brace and cane",
                    "failed repair with prescribed knee brace and crutch",
                    "failed repair with prescribed knee brace and crutches",
                    "failed repair with prescribed knee brace and walker",
                    "post-surgical patellar instability with brace and cane",
                    "post-surgical patellar instability with brace and walker",
                    "post-surgical patellar instability with prescribed knee brace and cane",
                    "post-surgical patellar instability with prescribed knee brace and walker",
                ),
            ),
        ),
        evidence_tips=(
            "Keep prescriptions/records for knee braces AND assistive devices (cane/walker) plus operative reports showing ligament tear/repair status (post-Feb 7, 2021 DC 5257 criteria).",
        ),
    ),
    CfrConditionSpec(
        dc_code="5201",
        title="Arm / Shoulder Limitation of Motion",
        cfr_section="38 CFR § 4.71a",
        category="Musculoskeletal",
        dbq_name="DBQ Shoulder and Arm Conditions",
        anchors=("shoulder", "rotator cuff", "labrum", "impingement", "arm"),
        tiers=(
            CfrTier(20, "Motion limited at shoulder level (90°), major or minor arm, or painful motion minimum under § 4.59 (20% minimum for DC 5201).", ("shoulder pain", "cannot raise arm", "shoulder level", "overhead", "rotator cuff", "impingement")),
            CfrTier(30, "Motion limited midway between side and shoulder level (major arm; 20% minor arm).", ("midway between side", "limited midway", "45 degrees")),
            CfrTier(40, "Motion limited at 25° from side (major arm; 30% minor arm).", ("25 degrees",)),
        ),
        secondary_prompts=(
            "Cervical radiculopathy or opposite shoulder compensation (bilateral factor § 4.26).",
        ),
        evidence_tips=(
            "Note dominant (major) vs non-dominant (minor) arm and exact angle/task where pain stops motion.",
        ),
    ),
    CfrConditionSpec(
        dc_code="8100",
        title="Migraine Headaches",
        cfr_section="38 CFR § 4.124a",
        category="Neurological",
        dbq_name="DBQ Headaches (Including Migraine Headaches)",
        anchors=("migraine", "headache", "photophobia", "aura", "prostrating"),
        tiers=(
            CfrTier(0, "With less frequent attacks.", ("headache", "tension headache")),
            CfrTier(10, "Characteristic prostrating attacks averaging one in 2 months over last several months.", ("once in 2 months", "every two months", "dark room", "prostrating")),
            CfrTier(30, "Characteristic prostrating attacks occurring on an average once a month over last several months.", ("once a month", "monthly prostrating", "lie down in dark room")),
            CfrTier(50, "Very frequent completely prostrating and prolonged attacks productive of severe economic inadaptability.", ("completely prostrating", "missed work", "lost work", "weekly migraine", "multiple times a week", "prolonged", "bedridden", "sick leave")),
        ),
        secondary_prompts=(
            "Commonly claimed secondary to PTSD/anxiety, cervical spine strain, tinnitus, or TBI.",
        ),
        evidence_tips=(
            "Maintain a dated migraine log: start/end time, pain level, 'prostrating' need to lie in a dark quiet room, medications, and missed work/family hours.",
        ),
    ),
    CfrConditionSpec(
        dc_code="8520",
        title="Sciatica / Lower Extremity Radiculopathy",
        cfr_section="38 CFR § 4.124a",
        category="Neurological",
        dbq_name="DBQ Peripheral Nerves Conditions",
        anchors=("sciatica", "radiculopathy", "sciatic", "leg", "foot drop", "lumbar nerve"),
        tiers=(
            CfrTier(10, "Mild incomplete paralysis.", ("tingling", "mild numbness", "pins and needles", "radiating pain")),
            CfrTier(20, "Moderate incomplete paralysis.", ("numbness", "burning leg", "shooting pain down leg", "sciatica", "weakness in leg")),
            CfrTier(40, "Moderately severe incomplete paralysis.", ("moderately severe", "severe leg weakness", "frequent tripping")),
            CfrTier(60, "Severe incomplete paralysis with marked muscular atrophy.", ("marked muscular atrophy", "marked atrophy")),
            CfrTier(80, "Complete paralysis (foot dangles and drops; no active movement below the knee).", ("foot drop", "complete paralysis", "foot dangles")),
        ),
        secondary_prompts=(
            "Very commonly secondary to lumbar spine (DC 5237/5242). Rate each leg separately to trigger § 4.26 bilateral factor.",
        ),
        evidence_tips=(
            "Specify exact nerve distribution and left/right/both legs; request EMG/nerve study if symptoms are persistent.",
        ),
    ),
    CfrConditionSpec(
        dc_code="6260",
        title="Tinnitus (Recurrent)",
        cfr_section="38 CFR § 4.87",
        category="Auditory",
        dbq_name="DBQ Hearing Loss and Tinnitus",
        anchors=("tinnitus", "ringing in ears", "ear ringing", "buzzing in ears", "ears ringing"),
        tiers=(
            CfrTier(10, "Recurrent tinnitus (single 10% max regardless of unilateral or bilateral).", ("ringing in ears", "tinnitus", "buzzing", "hissing", "high pitched")),
        ),
        secondary_prompts=(
            "Can support secondary claims for migraines (DC 8100) or anxiety/sleep disturbance (§ 4.130) with medical nexus.",
        ),
        evidence_tips=(
            "Document MOS/noise exposure history and whether ringing is constant or recurrent.",
        ),
    ),
    CfrConditionSpec(
        dc_code="6847",
        title="Sleep Apnea Syndromes (Obstructive, Central, Mixed)",
        cfr_section="38 CFR § 4.97",
        category="Respiratory",
        dbq_name="DBQ Sleep Apnea",
        anchors=("sleep apnea", "apnea", "cpap", "bipap", "sleep study", "polysomnogram", "hypersomnolence"),
        tiers=(
            CfrTier(0, "Asymptomatic with documented sleep disorder breathing.", ("snoring", "apnea")),
            CfrTier(30, "Persistent daytime hypersomnolence.", ("daytime sleepiness", "hypersomnolence", "nodding off")),
            CfrTier(50, "Requires use of breathing assistance device such as CPAP machine.", ("cpap", "bipap", "breathing machine")),
            CfrTier(100, "Chronic respiratory failure with CO2 retention, cor pulmonale, or requires tracheostomy.", ("tracheostomy", "respiratory failure", "cor pulmonale")),
        ),
        secondary_prompts=(
            "Frequently investigated secondary to rhinitis/sinusitis, asthma, or PTSD/weight gain (requires sleep study diagnosis + medical nexus).",
        ),
        evidence_tips=(
            "Check current 38 CFR § 4.97 status before filing as VA has periodically proposed updates to DC 6847 criteria.",
        ),
    ),
    CfrConditionSpec(
        dc_code="7206",
        title="GERD / Esophageal Stricture (Post-May 2024 Criteria)",
        cfr_section="38 CFR § 4.114 (DC 7206 / DC 7203)",
        category="Digestive",
        dbq_name="DBQ Esophageal Disorders",
        anchors=("gerd", "reflux", "esophageal", "esophagus", "stricture", "dysphagia", "heartburn", "peg tube"),
        tiers=(
            CfrTier(0, "Documented history without daily symptoms or requirement for daily medications (GERD/heartburn without documented stricture generally rates 0% under May 2024 DC 7206).", ("gerd", "heartburn", "acid reflux", "omeprazole")),
            CfrTier(10, "Documented history of esophageal stricture(s) requiring daily medications to control dysphagia otherwise asymptomatic.", ("stricture requiring daily medication", "dysphagia", "difficulty swallowing")),
            CfrTier(30, "Esophageal stricture(s) causing dysphagia requiring dilatation 1–2 times per year (DC 7206/7203).", ("dilation", "dilatation", "esophageal stricture")),
            CfrTier(50, "Esophageal stricture(s) causing dysphagia requiring dilatation 3+ times per year, steroid dilatation, or esophageal stent (DC 7206/7203).", ("three dilatations", "3 dilatations", "steroid dilatation", "esophageal stent")),
            CfrTier(80, "Aspiration, undernutrition, or substantial weight loss with surgical correction or PEG tube (DC 7206/7203).", ("peg tube", "aspiration", "undernutrition", "substantial weight loss")),
        ),
        secondary_prompts=(
            "Often secondary to NSAID/pain-medication use or chronic stress/PTSD.",
        ),
        evidence_tips=(
            "Keep endoscopy/barium swallow reports and records of dysphagia, dilatations, stents, or weight loss; verify May 2024 DC 7206/7203 rules with your VSO.",
        ),
    ),
    CfrConditionSpec(
        dc_code="7319",
        title="Irritable Bowel Syndrome (IBS)",
        cfr_section="38 CFR § 4.114 (Post-May 2024 Criteria)",
        category="Digestive",
        dbq_name="DBQ Intestinal Conditions",
        anchors=("ibs", "irritable bowel", "bowel", "diarrhea", "constipation", "abdominal pain", "stomach cramp"),
        tiers=(
            CfrTier(10, "Abdominal pain related to defecation at least once during the previous 3 months PLUS 2+ listed bowel symptoms (e.g., change in stool frequency/form, mucus, bloating/distention, altered defecation) (May 2024 criteria).", ("ibs", "cramping", "bloating", "abdominal pain")),
            CfrTier(20, "Abdominal pain related to defecation at least 3 days per month during previous 3 months PLUS 2+ listed bowel symptoms.", ("3 days per month", "three days per month", "diarrhea", "constipation", "urgent bathroom")),
            CfrTier(30, "Abdominal pain related to defecation at least 1 day per week during previous 3 months PLUS 2+ listed bowel symptoms.", ("1 day per week", "one day per week", "weekly abdominal pain", "every week")),
        ),
        secondary_prompts=(
            "Secondary to PTSD/anxiety/depression or Gulf War / PACT Act presumptive considerations.",
        ),
        evidence_tips=(
            "Log abdominal pain days per week/month AND co-occurring bowel symptoms (stool frequency/form, bloating, mucus, straining/urgency).",
        ),
    ),
    CfrConditionSpec(
        dc_code="7804",
        title="Scars (Painful or Unstable)",
        cfr_section="38 CFR § 4.118",
        category="Skin",
        dbq_name="DBQ Scars / Disfigurement",
        anchors=("scar", "scars", "incision"),
        tiers=(
            CfrTier(10, "One or two scars that are unstable or painful.", ("painful scar", "tender scar", "scar hurts", "scar reopens")),
            CfrTier(20, "Three or four scars that are unstable or painful.", ("multiple scars", "several scars")),
            CfrTier(30, "Five or more scars that are unstable or painful.", ("five scars",)),
        ),
        evidence_tips=(
            "Measure scar dimensions, note pain on touch/clothing friction, and photograph with ruler.",
        ),
    ),
)

CATALOG_BY_DC: dict[str, CfrConditionSpec] = {spec.dc_code: spec for spec in PART4_CATALOG}


def serialize_catalog() -> list[dict[str, Any]]:
    return [
        {
            "dc_code": spec.dc_code,
            "title": spec.title,
            "cfr_section": spec.cfr_section,
            "category": spec.category,
            "dbq_name": spec.dbq_name,
            "tiers": [
                {"pct": t.pct, "summary": t.summary, "indicators": list(t.indicators)}
                for t in spec.tiers
            ],
            "secondary_prompts": list(spec.secondary_prompts),
            "evidence_tips": list(spec.evidence_tips),
        }
        for spec in PART4_CATALOG
    ]


def _compile_anchor(anchor: str) -> re.Pattern[str]:
    if anchor.endswith("*"):
        stem = re.escape(anchor[:-1].lower())
        return re.compile(rf"(?<!\w){stem}[a-z]*", re.IGNORECASE)
    return re.compile(rf"(?<!\w){re.escape(anchor.lower())}(?:es|s)?(?!\w)", re.IGNORECASE)


def _phrase_regex(phrase: str) -> re.Pattern[str]:
    esc = re.escape(phrase.lower())
    if phrase.lower().endswith(("a", "e", "d", "k", "m", "n", "p", "r", "t")):
        esc = esc + r"s?"
    return re.compile(rf"(?<!\w){esc}(?!\w)", re.IGNORECASE)


def _unwrap_paragraphs(raw_text: str) -> list[str]:
    """Join soft line wraps inside paragraphs while preserving list/header/form-field boundaries.

    Carries negating list headers (e.g. 'Denies:') onto subsequent bullet lines and prevents
    standalone negative lines ('No headaches today\\nBack pain 8/10') from leaking negation.
    """
    paragraphs: list[str] = []
    current: list[str] = []
    active_neg_prefix: str | None = None

    for raw_line in _normalize_text(raw_text).splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            active_neg_prefix = None
            continue

        bullet_m = _BULLET_LINE_RE.match(raw_line)
        if bullet_m and active_neg_prefix:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            paragraphs.append(f"{active_neg_prefix} {bullet_m.group(1).strip()}")
            continue

        if _NEGATING_HEADER_RE.match(stripped):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            active_neg_prefix = stripped.rstrip(":").strip()
            paragraphs.append(stripped)
            continue

        if _LIST_HEADER_RE.match(raw_line):
            active_neg_prefix = None
            if current:
                paragraphs.append(" ".join(current))
            current = [stripped]
            continue

        # Keep "No headaches today\nBack pain 8/10" separate when previous line looks complete.
        if (
            current
            and _NEGATED_LEAD_LINE_RE.match(current[-1])
            and not _INCOMPLETE_WRAP_END_RE.search(current[-1])
            and stripped[:1].isupper()
        ):
            paragraphs.append(" ".join(current))
            current = [stripped]
            continue

        active_neg_prefix = None
        current.append(stripped)

    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def _is_negated(text: str, match_start: int, match_end: int) -> bool:
    """Detect prefix clause negation (incl. comma lists & negated reporting verbs) and trailing negation."""
    norm = _normalize_text(text)

    # 1. Trailing negation: separator-required bare no/never/0, or explicit trailing verb denials
    suffix = norm[match_end : match_end + 36]
    if _TRAILING_SEP_NEG_RE.match(suffix) or _TRAILING_VERB_NEG_RE.match(suffix):
        return True

    # 2. Prefix scope within the current sentence
    prefix = norm[:match_start]
    sentence = re.split(r"[.;!?]", prefix)[-1]

    # Always break at contrast conjunctions ("but", "however", "although", etc.)
    last_contrast = None
    for cm in _CONTRAST_CONJ_RE.finditer(sentence):
        last_contrast = cm
    if last_contrast is not None:
        sentence = sentence[last_contrast.end() :]

    # Break at reporting verbs ONLY when NOT directly governed by an immediately preceding negation.
    last_break = None
    for rm in _REPORTING_VERB_RE.finditer(sentence):
        before = sentence[: rm.start()]
        if not _DIRECT_GOV_RE.search(before):
            last_break = rm
    if last_break is not None:
        sentence = sentence[last_break.end() :]

    return bool(_PREFIX_NEGATION_RE.search(sentence))


def _excerpt_around(text: str, start: int, end: int, max_len: int = 240) -> str:
    if len(text) <= max_len:
        return text
    half = max(20, (max_len - (end - start)) // 2)
    lo = max(0, start - half)
    hi = min(len(text), end + half)
    snippet = text[lo:hi].strip()
    if lo > 0:
        snippet = "…" + snippet
    if hi < len(text):
        snippet = snippet + "…"
    return snippet


def match_transcripts_to_cfr(
    pages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Offline quote-grounded *possible evidence* mapper from transcripts to 38 CFR Part 4."""
    results: list[dict[str, Any]] = []
    for spec in PART4_CATALOG:
        anchor_res = [_compile_anchor(a) for a in spec.anchors]
        tier_patterns = [(t.pct, [(ph, _phrase_regex(ph)) for ph in t.indicators]) for t in spec.tiers]
        matched_tiers: dict[int, list[dict[str, Any]]] = {}
        seen_quotes: set[tuple[int, str, int, str]] = set()

        for page in pages:
            raw_text = _normalize_text(str(page.get("text") or "")).strip()
            if not raw_text:
                continue
            doc_title = str(page.get("doc_title") or "Document")
            page_num = int(page["page_number"]) if page.get("page_number") is not None else 0
            verified = bool(page.get("verified"))

            for para in _unwrap_paragraphs(raw_text):
                units = [u.strip() for u in re.split(r"(?<=[.!?;])\s+", para) if u.strip()]
                if not units:
                    continue
                unit_has_anchor = [any(ar.search(u) for ar in anchor_res) for u in units]
                for idx, clean_unit in enumerate(units):
                    near_anchor = unit_has_anchor[idx] or (
                        idx > 0 and unit_has_anchor[idx - 1]
                    ) or (
                        idx + 1 < len(units) and unit_has_anchor[idx + 1]
                    )
                    if not near_anchor:
                        continue
                    for pct, patterns in tier_patterns:
                        for phrase, rx in patterns:
                            matched_positive = False
                            for m in rx.finditer(clean_unit):
                                if _is_negated(clean_unit, m.start(), m.end()):
                                    continue
                                quote = _excerpt_around(clean_unit, m.start(), m.end())
                                key = (pct, doc_title, page_num, quote)
                                if key not in seen_quotes:
                                    seen_quotes.add(key)
                                    matched_tiers.setdefault(pct, []).append(
                                        {
                                            "indicator": phrase,
                                            "quote": quote,
                                            "doc_title": doc_title,
                                            "page_number": page_num,
                                            "verified": verified,
                                        }
                                    )
                                matched_positive = True
                                break
                            if matched_positive:
                                break

        if matched_tiers:
            highest_tier = max(matched_tiers)
            verified_tiers = [
                pct for pct, cits in matched_tiers.items() if any(c["verified"] for c in cits)
            ]
            verified_highest = max(verified_tiers) if verified_tiers else None
            tier_entries = [
                {
                    "pct": pct,
                    "summary": next(t.summary for t in spec.tiers if t.pct == pct),
                    "citations": matched_tiers[pct],
                }
                for pct in sorted(matched_tiers, reverse=True)
            ]
            results.append(
                {
                    "dc_code": spec.dc_code,
                    "title": spec.title,
                    "cfr_section": spec.cfr_section,
                    "category": spec.category,
                    "dbq_name": spec.dbq_name,
                    "label": "possible_evidence",
                    "highest_matched_tier": highest_tier,
                    "verified_highest_tier": verified_highest,
                    "matched_tiers": tier_entries,
                    "secondary_prompts": list(spec.secondary_prompts),
                    "evidence_tips": list(spec.evidence_tips),
                }
            )
    results.sort(
        key=lambda r: (
            r["verified_highest_tier"] if r["verified_highest_tier"] is not None else -1,
            r["highest_matched_tier"],
        ),
        reverse=True,
    )
    return results
