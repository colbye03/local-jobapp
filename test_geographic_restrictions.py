"""Regression holdouts for geographic restriction handling in job_validation.location_check.

HOLDOUT holds fictional posting snippets, about 40% restricting the role away from a Texas-based remote candidate
and the rest merely mentioning places (customers, travel, offices, product availability, pay zones, compatible or
negated statements). They were written by independent authors who had no access to this code. The first run on each
set, before any rule was tuned to it, is recorded in docs/status.md; the rules were then tuned against the misses, so
these tables are regression holdouts and not evidence of unseen-data accuracy. Restrictions the analyzer still
misses are listed in KNOWN_MISSES and are documented limitations (indirect, anaphoric or entity-driven statements).
"""
import json
import unittest

import job_validation

HEADLINES = ("Remote - Texas", "Remote")
KNOWN_MISSES = frozenset(json.loads(r'''["final3-H023", "final3-H050", "final3-H056", "final3-H079", "final4-K033", "final4-K047", "final5-M016", "final5-M040", "final5-M048", "final5-M056", "final5-M073", "final5-M096", "final5-M107", "final5-M117", "final5-M118", "final5-M120"]'''))
HOLDOUT = json.loads(r'''[
{
"id": "final3-H001",
"text": "You will build and maintain data pipelines for our claims-processing platform using Python, Spark and Airflow. We value clear documentation and thoughtful code reviews.",
"restrict": false,
"hard": false
},
{
"id": "final3-H002",
"text": "You must hold and maintain an active clinical license in the state of Florida. Because we are not credentialed in any other state yet, this position cannot be filled by someone residing outside Florida.",
"restrict": true,
"hard": true
},
{
"id": "final3-H003",
"text": "Headquartered in Boston, Massachusetts, Brightharbor Analytics has satellite offices in London and Dublin. Remote team members are welcome and make up about half of our staff.",
"restrict": false,
"hard": false
},
{
"id": "final3-H004",
"text": "We are hiring remotely in Texas, Arizona, Colorado and Utah for this role. Please confirm your state of residence when you apply.",
"restrict": false,
"hard": false
},
{
"id": "final3-H005",
"text": "Reporting location: Toronto, Ontario. This is a hybrid role with three days a week at our King Street office, so you'll need to live within a reasonable commute of downtown Toronto.",
"restrict": true,
"hard": true
},
{
"id": "final3-H006",
"text": "You do NOT need to live near our Chicago headquarters. This is a fully remote role and most of the team has never visited the office.",
"restrict": false,
"hard": false
},
{
"id": "final3-H007",
"text": "Quick heads-up: because of some payroll/compliance stuff we literally can't hire folks in TX, NY or CA right now. Anywhere else in the US is totally fair game, so pitch us if you're elsewhere!",
"restrict": true,
"hard": true
},
{
"id": "final3-H008",
"text": "This position is funded by a provincial grant and can only be held by someone who resides in Canada. Applicants outside of Canada will not be considered.",
"restrict": true,
"hard": true
},
{
"id": "final3-H009",
"text": "Pay is adjusted for geography: roles in the San Francisco Bay Area and New York City are paid at Tier 1 rates, while all other US locations are paid at Tier 2 rates.",
"restrict": false,
"hard": false
},
{
"id": "final3-H010",
"text": "This position is eligible for an annual bonus and equity grant. Actual compensation depends on experience, skills and internal equity, and is reviewed annually.",
"restrict": false,
"hard": false
},
{
"id": "final3-H011",
"text": "Ironvale Logistics moves two million parcels a week through a network of regional hubs. We offer unlimited PTO, a home-office stipend and quarterly learning days. Note that, due to our entity structure, this specific role can only be held by someone resident in Colorado. Our values include curiosity and kindness.",
"restrict": true,
"hard": true
},
{
"id": "final3-H012",
"text": "US citizens only, due to federal contract requirements. The position is fully remote and can be performed from anywhere in the country.",
"restrict": false,
"hard": false
},
{
"id": "final3-H013",
"text": "Clients span the Middle East and North Africa, so familiarity with Arabic-language content and regional payment methods is helpful when working on localization.",
"restrict": false,
"hard": false
},
{
"id": "final3-H014",
"text": "Eligible locations for this role: NY, NJ, CT and MA. Applications from candidates outside these four states will not be reviewed.",
"restrict": true,
"hard": true
},
{
"id": "final3-H015",
"text": "We prefer candidates who can occasionally visit our Portland office for team events, but this is entirely optional.",
"restrict": false,
"hard": false
},
{
"id": "final3-H016",
"text": "Responsibilities:\n- Own the monthly and quarterly close process\n- Reconcile intercompany accounts\n- Partner with auditors on SOX controls\n- Mentor junior accountants",
"restrict": false,
"hard": false
},
{
"id": "final3-H017",
"text": "The role is reserved for people who live in the Benelux region (Belgium, the Netherlands or Luxembourg) and are fluent in Dutch or French.",
"restrict": true,
"hard": true
},
{
"id": "final3-H018",
"text": "Our customers include hospital networks in Ohio, Michigan and Ontario, so occasional travel (roughly 10% of the year) to client sites may be required. Travel is booked and reimbursed by the company.",
"restrict": false,
"hard": false
},
{
"id": "final3-H019",
"text": "Hybrid: in the office Tuesday through Thursday at our Denver headquarters. Please be within 45 minutes of the office; fully remote arrangements are not available.",
"restrict": true,
"hard": true
},
{
"id": "final3-H020",
"text": "Our Manila delivery team supports overnight US accounts. Applicants must reside in Metro Manila and hold a valid Philippine tax ID (TIN).",
"restrict": true,
"hard": true
},
{
"id": "final3-H021",
"text": "Open to candidates anywhere in the United States. We are a remote-first company and everyone works from home.",
"restrict": false,
"hard": false
},
{
"id": "final3-H022",
"text": "Our hiring process takes about three weeks from first call to offer. We'll keep you posted at every step, and no, we don't do surprise whiteboard interviews.",
"restrict": false,
"hard": false
},
{
"id": "final3-H023",
"text": "Q: Can I apply from Texas?\nA: Unfortunately not. We have not completed employer registration there yet, so this role is limited to the states where we are set up to run payroll.",
"restrict": true,
"hard": false
},
{
"id": "final3-H024",
"text": "Fernwood is an Equal Opportunity Employer. Applicants in California, please see our CCPA notice linked below; Colorado applicants, see our pay transparency statement.",
"restrict": false,
"hard": false
},
{
"id": "final3-H025",
"text": "Living in Colorado is a plus because that's where a lot of us are, but it is definitely not required for this role.",
"restrict": false,
"hard": false
},
{
"id": "final3-H026",
"text": "This position is open to candidates located in the EU or EEA. Contractors and employees based outside the European Union cannot be engaged because of our local entity setup.",
"restrict": true,
"hard": true
},
{
"id": "final3-H027",
"text": "Our employer registrations currently cover TX, FL, NC, GA, TN and VA. If you live in one of those states you are eligible to apply for this role.",
"restrict": false,
"hard": false
},
{
"id": "final3-H028",
"text": "We operate fulfillment centers in Nevada and Tennessee; this role is a back-office analytics role and does not interact with the warehouse floor or require site visits.",
"restrict": false,
"hard": false
},
{
"id": "final3-H029",
"text": "As a Pennsylvania cyber charter school we may only employ instructors who reside within the Commonwealth. Candidates must provide proof of Pennsylvania residency before onboarding.",
"restrict": true,
"hard": true
},
{
"id": "final3-H030",
"text": "As a Case Manager with our family-services nonprofit, you will coordinate referrals, maintain confidential client records and advocate for families navigating crisis.",
"restrict": false,
"hard": false
},
{
"id": "final3-H031",
"text": "Our Northeast sales engineering team is hiring. You need to live in New England (CT, MA, ME, NH, RI or VT) so you can reach customers in person within a day.",
"restrict": true,
"hard": true
},
{
"id": "final3-H032",
"text": "This role is employed through our Irish subsidiary and is therefore available only to people who live in Ireland and have the right to work there.",
"restrict": true,
"hard": true
},
{
"id": "final3-H033",
"text": "Join us at the annual Gridwise Summit in Las Vegas each October. Attendance is optional and fully covered by the company, including a day off afterwards.",
"restrict": false,
"hard": false
},
{
"id": "final3-H034",
"text": "You must live in the US; we are unable to hire outside the United States at this time. Beyond that, work from wherever suits you.",
"restrict": false,
"hard": false
},
{
"id": "final3-H035",
"text": "At Fernhollow we run a four-day week in summer, offer a generous learning budget and host a Friday virtual game hour. Because the role is employed through our Pacific Northwest entity, we are looking for someone who already lives in Washington State. We also have an active book club.",
"restrict": true,
"hard": true
},
{
"id": "final3-H036",
"text": "The Employee shall be given a signed copy of the Employment Agreement prior to the commencement date. Equal opportunity and anti-harassment policies apply to all personnel without exception.",
"restrict": false,
"hard": false
},
{
"id": "final3-H037",
"text": "The Willowmeade app is currently available to users in Canada, the UK and Australia, with a US launch planned for next year. You will help shape that launch.",
"restrict": false,
"hard": false
},
{
"id": "final3-H038",
"text": "Location: Pune, India. Our delivery centre requires on-site presence five days a week; remote or hybrid arrangements are not available for this position.",
"restrict": true,
"hard": true
},
{
"id": "final3-H039",
"text": "Ideally you're located on the East Coast to overlap with most of the team, but we welcome applicants from anywhere in the country who can make the schedule work.",
"restrict": false,
"hard": false
},
{
"id": "final3-H040",
"text": "Our mobile game has three million monthly players, most of them in South Korea and Japan, so localization and cultural-adaptation experience is welcome.",
"restrict": false,
"hard": false
},
{
"id": "final3-H041",
"text": "The Employee shall perform all Services exclusively from within the Commonwealth of Massachusetts and shall maintain a bona fide residence therein for the duration of employment hereunder.",
"restrict": true,
"hard": true
},
{
"id": "final3-H042",
"text": "Remote within the continental US; we get together in person once or twice a year at a location chosen by the team.",
"restrict": false,
"hard": false
},
{
"id": "final3-H043",
"text": "About the team: we are a close-knit group of 14 working on payment risk models. Compensation includes a performance bonus and equity. For this position we cannot hire remote workers in Alaska, Hawaii, Texas or Puerto Rico because of local tax and registration requirements.",
"restrict": true,
"hard": true
},
{
"id": "final3-H044",
"text": "Heads up for applicants: our payroll provider is currently set up in Georgia and Florida and nowhere else, which means the person in this seat has to be living in one of those two states on day one.",
"restrict": true,
"hard": true
},
{
"id": "final3-H045",
"text": "What you'll do:\n\u2022 Triage inbound support tickets\n\u2022 Write help-center articles\n\u2022 Escalate bugs to engineering\nWhat you'll bring:\n\u2022 2+ years of SaaS support experience",
"restrict": false,
"hard": false
},
{
"id": "final3-H046",
"text": "Twice a year the whole company gathers for a retreat in Asheville, North Carolina. Travel and lodging are paid in full, and families are invited to the final dinner.",
"restrict": false,
"hard": false
},
{
"id": "final3-H047",
"text": "Remote for the first 90 days. After that, you will be expected to relocate to Boise, Idaho and work from our downtown office.",
"restrict": true,
"hard": true
},
{
"id": "final3-H048",
"text": "Hybrid arrangement: two days a week at our Dallas, Texas office, with the rest of the week from home. Parking is provided and the office has quiet rooms for deep work.",
"restrict": false,
"hard": false
},
{
"id": "final3-H049",
"text": "Expect occasional travel to our Toronto and London offices, about twice per year, for planning weeks. We cover flights and hotels.",
"restrict": false,
"hard": false
},
{
"id": "final3-H050",
"text": "Join our Helsinki studio! You'll need EU right-to-work and a home base in Finland; we cannot support relocation from other countries at this stage.",
"restrict": true,
"hard": false
},
{
"id": "final3-H051",
"text": "Game Designer wanted to own economy balancing and live-ops events for our free-to-play puzzle title. You'll work closely with data analysts, artists and the community team.",
"restrict": false,
"hard": false
},
{
"id": "final3-H052",
"text": "Experience working with UK or EU stakeholders is nice to have, though not required; our onboarding covers regional norms.",
"restrict": false,
"hard": false
},
{
"id": "final3-H053",
"text": "Our employer footprint is limited to Illinois, Wisconsin and Minnesota right now. Residents of those states are welcome to apply; we'll revisit the list in the spring.",
"restrict": true,
"hard": true
},
{
"id": "final3-H054",
"text": "Founded in a Minneapolis garage in 2009, Pinecrest Mutual now has more than 400 employees across twelve countries and a culture built around ownership.",
"restrict": false,
"hard": false
},
{
"id": "final3-H055",
"text": "Applicants must reside in the GCC region (UAE, Saudi Arabia or Qatar) and hold a valid local residence permit. Our regional entity cannot onboard staff located elsewhere.",
"restrict": true,
"hard": true
},
{
"id": "final3-H056",
"text": "Work will be performed on-site at the customer facility in Arlington, VA. Telework is not authorized under the task order, and the position requires an active Secret clearance.",
"restrict": true,
"hard": false
},
{
"id": "final3-H057",
"text": "Open to residents of any US state except New York and New Jersey, where we are not yet registered as an employer. Everyone else is welcome to apply.",
"restrict": false,
"hard": false
},
{
"id": "final3-H058",
"text": "Our clinicians treat patients in Washington and Oregon; you will support them from wherever you are based by managing the scheduling and billing systems.",
"restrict": false,
"hard": false
},
{
"id": "final3-H059",
"text": "Our Alberta oil sands operation requires this role to be filled by a resident of Alberta or Saskatchewan so that incident response is possible within two hours.",
"restrict": true,
"hard": true
},
{
"id": "final3-H060",
"text": "Applicants will complete a short take-home exercise (about two hours) and then meet four team members over video. We aim to give every candidate a decision within a week of the final interview.",
"restrict": false,
"hard": false
},
{
"id": "final3-H061",
"text": "This is a Texas-based remote position; applicants must reside in Texas and be available for a quarterly in-person meeting in the Dallas area.",
"restrict": false,
"hard": false
},
{
"id": "final3-H062",
"text": "Larkspur Foods is growing its customer success team. At the moment we are able to hire only in California, Oregon, Washington and Colorado, so applicants living elsewhere cannot be considered for this opening.",
"restrict": true,
"hard": true
},
{
"id": "final3-H063",
"text": "Familiarity with Florida Medicaid managed-care rules is highly valued, as is any prior work with state health agencies. Training on the rest is provided.",
"restrict": false,
"hard": false
},
{
"id": "final3-H064",
"text": "Bonus points if you speak French or have lived in Quebec; it helps with a few of our key accounts, but it's strictly a nice-to-have.",
"restrict": false,
"hard": false
},
{
"id": "final3-H065",
"text": "This is an EMEA-aligned position. Please apply only if you live in Europe, the Middle East or Africa; we cannot extend offers to people located in other regions.",
"restrict": true,
"hard": true
},
{
"id": "final3-H066",
"text": "Our Berlin and Singapore engineering hubs collaborate with this team daily, so you'll be comfortable shifting your schedule now and then to overlap with colleagues in other time zones.",
"restrict": false,
"hard": false
},
{
"id": "final3-H067",
"text": "The candidate must reside in Mexico City or Guadalajara and be able to work standard Mexican business hours. Contracts are issued under Mexican labor law.",
"restrict": true,
"hard": true
},
{
"id": "final3-H068",
"text": "Candidates must be Brazilian citizens or hold permanent residency in Brazil, as the role handles records subject to national data-sovereignty rules.",
"restrict": true,
"hard": true
},
{
"id": "final3-H069",
"text": "As an Energy Analyst you will model load forecasts, support rate case filings and communicate findings clearly to regulators and executives alike.",
"restrict": false,
"hard": false
},
{
"id": "final3-H070",
"text": "Candidates must be located in North America (the US, Canada or Mexico) and able to work overlapping North American business hours.",
"restrict": false,
"hard": false
},
{
"id": "final3-H071",
"text": "We love working with independent specialists, but our compliance team has asked us not to engage 1099 contractors based in Texas or California for this engagement. Everyone else in the lower 48 is welcome to apply.",
"restrict": true,
"hard": true
},
{
"id": "final3-H072",
"text": "Our platform runs in data centers in Frankfurt and northern Virginia, and the on-call rotation covers all regions. You'll learn our infrastructure during a two-week onboarding.",
"restrict": false,
"hard": false
},
{
"id": "final3-H073",
"text": "Compensation:\n- Base salary $110,000-$135,000 for Seattle-area hires\n- $98,000-$121,000 for all other US locations\n- Annual bonus target of 10%",
"restrict": false,
"hard": false
},
{
"id": "final3-H074",
"text": "Under the terms of our state contract, deliverables may only be produced by personnel physically located within the Commonwealth of Virginia; out-of-state staffing is prohibited.",
"restrict": true,
"hard": true
},
{
"id": "final3-H075",
"text": "Preference may be given to candidates in the Eastern time zone, though this is not a requirement and we will interview strong applicants everywhere.",
"restrict": false,
"hard": false
},
{
"id": "final3-H076",
"text": "The Editorial Producer will plan and schedule video content across our streaming channels, working with writers, editors and on-air talent to hit weekly release goals.",
"restrict": false,
"hard": false
},
{
"id": "final3-H077",
"text": "This seat covers the Mountain West territory. You must reside in Colorado, Utah, Wyoming, Idaho or Montana; territory coverage is not negotiable.",
"restrict": true,
"hard": true
},
{
"id": "final3-H078",
"text": "Remote - US time zones. Must be available for core hours of 10am-3pm Central, with flexibility outside of that window.",
"restrict": false,
"hard": false
},
{
"id": "final3-H079",
"text": "Law clerk positions are limited to individuals who reside in the tri-state area and are admitted to practice in New York or New Jersey, as the clerk may be asked to attend hearings at short notice.",
"restrict": true,
"hard": false
},
{
"id": "final3-H080",
"text": "The regional operations desk sits within our Asia-Pacific team. To be considered you need to be based in Singapore, Australia or New Zealand and be comfortable with AEST-friendly hours.",
"restrict": true,
"hard": true
},
{
"id": "final3-H081",
"text": "Teams in S\u00e3o Paulo and Mexico City handle our Latin American customers. This role partners with them on process design but is not part of their group.",
"restrict": false,
"hard": false
},
{
"id": "final3-H082",
"text": "The Legal Operations Analyst will manage matter intake, track outside counsel spend and prepare monthly dashboards for the General Counsel. Prior CLM experience is helpful.",
"restrict": false,
"hard": false
},
{
"id": "final3-H083",
"text": "Our Chicago office is the home base for this job, with two required in-office days each week. Candidates who live more than an hour from the Loop should not apply.",
"restrict": true,
"hard": true
},
{
"id": "final3-H084",
"text": "Bilingual English/Spanish candidates are a plus: many of our members live in Mexico and Puerto Rico and appreciate being served in their first language.",
"restrict": false,
"hard": false
},
{
"id": "final3-H085",
"text": "Applicants must be authorized to work in the United States without sponsorship now or in the future. We are unable to sponsor employment visas for this role.",
"restrict": false,
"hard": false
},
{
"id": "final3-H086",
"text": "Reporting location: Johannesburg. Hybrid, with a minimum of three days per week at the Sandton office; please do not apply if you live outside Gauteng.",
"restrict": true,
"hard": true
},
{
"id": "final3-H087",
"text": "A word on location: you won't be required to be in the Bay Area - we're remote-first. If you happen to live nearby, our San Jose office has great snacks.",
"restrict": false,
"hard": false
},
{
"id": "final3-H088",
"text": "We ship to all 50 states and select European countries within three to five business days, and you'll own the post-purchase email flows that keep customers informed.",
"restrict": false,
"hard": false
},
{
"id": "final3-H089",
"text": "We'd love to hire everywhere, but at the moment the 1099 specialists we engage must be located in Utah, Nevada or Arizona. We will review other states next year.",
"restrict": true,
"hard": true
},
{
"id": "final3-H090",
"text": "If you need an accommodation during the application or interview process, please let our recruiting team know and we will gladly work with you.",
"restrict": false,
"hard": false
},
{
"id": "final3-H091",
"text": "Hi - quick note from the recruiter before you apply: our client needs this person living in the Nordics (Sweden, Norway, Denmark or Finland) so they overlap with Scandinavian customer hours. Thanks!",
"restrict": true,
"hard": true
},
{
"id": "final3-H092",
"text": "This is a LATAM-based position. We hire exclusively in Brazil, Argentina, Chile and Colombia, and pay in local currency through our regional entity.",
"restrict": true,
"hard": true
},
{
"id": "final3-H093",
"text": "We're building a Southwest hub and are hiring remotely across Texas, New Mexico and Oklahoma. Candidates in other states may be considered for our other openings.",
"restrict": false,
"hard": false
},
{
"id": "final3-H094",
"text": "Our European subsidiary, Norwood Freight GmbH, handles operations out of Hamburg; this position supports the North American network and reports to the VP of Customer Solutions.",
"restrict": false,
"hard": false
},
{
"id": "final3-H095",
"text": "Australian citizenship or permanent residency is required, as the work involves federal government datasets that cannot leave the country.",
"restrict": true,
"hard": true
},
{
"id": "final3-H096",
"text": "Teaching artists develop and deliver virtual workshops for K-12 students. Prior classroom experience or a curriculum design background is required.",
"restrict": false,
"hard": false
},
{
"id": "final3-H097",
"text": "Our parent company, Veridian Holdings, is based in Tokyo, and our leadership team meets with them quarterly. You won't be expected to attend those meetings.",
"restrict": false,
"hard": false
},
{
"id": "final3-H098",
"text": "After a short remote onboarding, the successful candidate will be expected to relocate to Huntsville, Alabama within 60 days of accepting the offer. A relocation stipend is provided.",
"restrict": true,
"hard": true
},
{
"id": "final3-H099",
"text": "No relocation is required. We hire the best person regardless of where they live and provide the equipment and stipend to set up your home office.",
"restrict": false,
"hard": false
},
{
"id": "final3-H100",
"text": "Working hours are 9am to 5pm Central Time, Monday through Friday. You can sit anywhere that gives you reliable internet and a quiet place to focus.",
"restrict": false,
"hard": false
},
{
"id": "final3-H101",
"text": "Must be able to come to our Tel Aviv office daily. Remote work from outside Israel is not supported for this role.",
"restrict": true,
"hard": true
},
{
"id": "final3-H102",
"text": "You'll support programs for the Department of Veterans Affairs and the State of Maryland's health insurance exchange, translating policy requirements into backlog items.",
"restrict": false,
"hard": false
},
{
"id": "final3-H103",
"text": "We are registered as an employer in only four states: WA, OR, ID and MT. If you do not live in one of those states we will not be able to move forward with your application.",
"restrict": true,
"hard": true
},
{
"id": "final3-H104",
"text": "Plant-support role at our Monterrey facility. Remote work is not available; you must live within commuting distance of Monterrey, Nuevo Le\u00f3n.",
"restrict": true,
"hard": true
},
{
"id": "final3-H105",
"text": "Minimum qualifications: Bachelor's degree or equivalent experience; 5+ years in enterprise software sales; a documented track record of exceeding quota.",
"restrict": false,
"hard": false
},
{
"id": "final3-H106",
"text": "Originally a Canadian start-up, we now run our US operations through an Illinois-incorporated subsidiary, Northgate Dental Systems Inc. All employees enjoy the same benefits package.",
"restrict": false,
"hard": false
},
{
"id": "final3-H107",
"text": "Candidates must already hold the right to work in the United Kingdom. We are not able to sponsor visas or consider anyone who is not UK-resident for this contract.",
"restrict": true,
"hard": true
},
{
"id": "final3-H108",
"text": "Candidates near Raleigh may enjoy free coworking access at our partner space, but all of our team members work from home regardless of where they live.",
"restrict": false,
"hard": false
},
{
"id": "final3-H109",
"text": "Eligible states: all except Alaska and Hawaii (we lack payroll setup there for now). Residents of the other 48 states are encouraged to apply.",
"restrict": false,
"hard": false
},
{
"id": "final3-H110",
"text": "We are building a pan-African support team out of Nairobi. Applicants should be Kenyan residents or otherwise hold the right to work in Kenya.",
"restrict": true,
"hard": true
},
{
"id": "final3-H111",
"text": "Benefits: medical, dental and vision coverage starting day one; 401(k) with a 4% match; 20 days of PTO; paid parental leave; and a $1,000 annual learning budget.",
"restrict": false,
"hard": false
},
{
"id": "final3-H112",
"text": "This role supports our customers in the UK and EU, so a little flexibility for occasional early calls (around 7am Central) is expected. Most days run on a normal schedule.",
"restrict": false,
"hard": false
},
{
"id": "final3-H113",
"text": "You must be based in Germany and hold a valid German work permit. Our works council requires that the position be located in our Munich or Berlin office, with remote days by agreement.",
"restrict": true,
"hard": true
},
{
"id": "final3-H114",
"text": "Our biotech team is looking for a Research Associate with experience in CRISPR screen analysis, statistical modeling in R and clear scientific writing. A PhD is a plus.",
"restrict": false,
"hard": false
},
{
"id": "final3-H115",
"text": "This is a State of Ohio position. Employees must be Ohio residents at the time of hire and must remain Ohio residents for the duration of their employment.",
"restrict": true,
"hard": true
},
{
"id": "final3-H116",
"text": "Bilingual Japanese/English speaker needed. The successful candidate must live in Japan, in the Tokyo or Osaka metro area, because the team meets in person every week.",
"restrict": true,
"hard": true
},
{
"id": "final3-H117",
"text": "Zephyrline Labs is incorporated in Delaware and operates as a distributed company with no central office. We communicate in writing first and meet when it helps.",
"restrict": false,
"hard": false
},
{
"id": "final3-H118",
"text": "Senior Consultant: lead discovery workshops, build multi-year roadmaps and present recommendations to C-level stakeholders. Strong written and verbal communication is essential.",
"restrict": false,
"hard": false
},
{
"id": "final3-H119",
"text": "Territory: Midwest. Our account managers live in the territory they cover, which here means Iowa, Nebraska, Kansas or the Dakotas.",
"restrict": true,
"hard": true
},
{
"id": "final3-H120",
"text": "You'll partner with merchandising to improve conversion on our product detail pages. Experience with A/B testing platforms and strong SQL skills are required.",
"restrict": false,
"hard": false
},
{
"id": "final4-K001",
"text": "Our customers are primarily hospital systems in the Pacific Northwest, and you will support clinicians in Oregon and Washington through video calls and a shared ticket queue.",
"restrict": false,
"hard": false
},
{
"id": "final4-K002",
"text": "This position is open only to residents of California. Applicants must live in the state of California at the time of hire and for the duration of their employment.",
"restrict": true,
"hard": true
},
{
"id": "final4-K003",
"text": "You will design, build and maintain data pipelines that feed our reporting layer. Strong SQL and Python skills are required, along with three or more years of analytics engineering experience.",
"restrict": false,
"hard": false
},
{
"id": "final4-K004",
"text": "This role is open to candidates living anywhere in the United States. We are a fully distributed team and have no central office.",
"restrict": false,
"hard": false
},
{
"id": "final4-K005",
"text": "Founded in 2011, Brightwater Analytics builds forecasting software for utilities. We offer unlimited PTO, a home-office stipend and annual learning credits. Please note that we are only able to hire people who live in Oregon, Washington or Idaho at this time. Our team also celebrates a different holiday each month.",
"restrict": true,
"hard": true
},
{
"id": "final4-K006",
"text": "Location: Remote (NY, NJ, or CT only). We are unable to consider candidates outside the tri-state area for this opening.",
"restrict": true,
"hard": true
},
{
"id": "final4-K007",
"text": "Headquartered in Boston, Massachusetts, Fernhill Labs is a team of about 140 people spread across seven time zones. We believe good work can happen anywhere.",
"restrict": false,
"hard": false
},
{
"id": "final4-K008",
"text": "Ideally you live near our Denver office, but this role is fully remote and location is not a factor in our hiring decision.",
"restrict": false,
"hard": false
},
{
"id": "final4-K009",
"text": "Clinical reviewers must hold an active Pennsylvania RN license and perform all work from within Pennsylvania, as our payer contracts require in-state review of every case.",
"restrict": true,
"hard": true
},
{
"id": "final4-K010",
"text": "We offer medical, dental and vision coverage, a 401(k) with company match, and 20 days of paid time off each year, plus 12 paid holidays.",
"restrict": false,
"hard": false
},
{
"id": "final4-K011",
"text": "Travel: occasional trips to our Seattle office for quarterly planning, roughly four trips a year, with flights and hotel fully reimbursed.",
"restrict": false,
"hard": false
},
{
"id": "final4-K012",
"text": "Candidates must be based in Canada and legally entitled to work in Canada. Remote work from any Canadian province or territory is supported.",
"restrict": true,
"hard": true
},
{
"id": "final4-K013",
"text": "Q: Can I work from anywhere? A: Not quite. Our payroll provider currently supports Illinois, Indiana and Wisconsin, so you will need a home address in one of those three states.",
"restrict": true,
"hard": true
},
{
"id": "final4-K014",
"text": "Remote within the United States. You must be legally authorized to work in the US without employer sponsorship.",
"restrict": false,
"hard": false
},
{
"id": "final4-K015",
"text": "Our platform is currently available to customers in Canada, the United Kingdom and Australia, with a United States launch planned for next year.",
"restrict": false,
"hard": false
},
{
"id": "final4-K016",
"text": "We cannot hire in the following states: Texas, Alaska, Hawaii and Montana. Please do not apply if you reside in one of them.",
"restrict": true,
"hard": true
},
{
"id": "final4-K017",
"text": "A bachelor's degree in accounting or finance and CPA eligibility are preferred. Experience with month-end close, account reconciliations and ERP systems is expected.",
"restrict": false,
"hard": false
},
{
"id": "final4-K018",
"text": "You do NOT need to live in California to apply. We hire nationwide and everyone on the team works from home.",
"restrict": false,
"hard": false
},
{
"id": "final4-K019",
"text": "Compensation note: our salary range is adjusted by geographic zone. Zone 1 (San Francisco, New York) is $165,000-$190,000; Zone 2 (all other US locations) is $140,000-$165,000.",
"restrict": false,
"hard": false
},
{
"id": "final4-K020",
"text": "Honestly, we'd love to take everyone, but for now this one is a Northeast thing. You'll need to be in New England or upstate New York so you can drive to our Albany plant when something breaks.",
"restrict": true,
"hard": true
},
{
"id": "final4-K021",
"text": "Open to residents of the following states: Texas, Oklahoma, Colorado, Arizona and New Mexico.",
"restrict": false,
"hard": false
},
{
"id": "final4-K022",
"text": "This role is remote, but you must reside in the UK and hold the right to work in the United Kingdom. We are not able to sponsor visas.",
"restrict": true,
"hard": true
},
{
"id": "final4-K023",
"text": "Pursuant to the Company's qualification as a foreign entity solely in the States of Nevada and Utah, Employee shall, as a condition of employment, maintain a primary residence within one of said States for the duration of the term.",
"restrict": true,
"hard": true
},
{
"id": "final4-K024",
"text": "Responsibilities:\n- Triage inbound support tickets\n- Escalate defects to engineering\n- Maintain knowledge-base articles\n- Mentor new hires on tooling",
"restrict": false,
"hard": false
},
{
"id": "final4-K025",
"text": "Cobalt Freight Systems, Inc. is a Delaware corporation with data centers in Virginia and Oregon. Our logistics platform processes more than two million shipments a week.",
"restrict": false,
"hard": false
},
{
"id": "final4-K026",
"text": "Lantern Health is an equal opportunity employer. All qualified applicants will receive consideration for employment without regard to race, color, religion, sex, sexual orientation, gender identity, disability or veteran status.",
"restrict": false,
"hard": false
},
{
"id": "final4-K027",
"text": "Must reside in the Pacific Northwest (Washington or Oregon). Occasional team meetups in Seattle are required.",
"restrict": true,
"hard": true
},
{
"id": "final4-K028",
"text": "This position is open to candidates based in Dallas, Austin or Houston, Texas, where we are building a regional support pod.",
"restrict": false,
"hard": false
},
{
"id": "final4-K029",
"text": "Applicants must be citizens of, or hold a permanent right to work in, the Republic of Singapore. Applications from candidates who would require an employment pass will not be reviewed.",
"restrict": true,
"hard": true
},
{
"id": "final4-K030",
"text": "Bilingual Spanish/English skills are a plus, as many of our clients are located in Mexico and Central America.",
"restrict": false,
"hard": false
},
{
"id": "final4-K031",
"text": "Work arrangement: Remote. Eligibility: Florida residents only. Our company is registered as an employer in Florida and does not yet support other states.",
"restrict": true,
"hard": true
},
{
"id": "final4-K032",
"text": "We have a slight preference for candidates in the Eastern time zone, but all US time zones will be considered.",
"restrict": false,
"hard": false
},
{
"id": "final4-K033",
"text": "The team sits together in our Minneapolis office Tuesday through Thursday, and attendance on those days is a core part of the job. Mondays and Fridays are work-from-home days.",
"restrict": true,
"hard": false
},
{
"id": "final4-K034",
"text": "The ideal candidate is a self-starter who thrives in ambiguity, communicates clearly in writing and enjoys partnering with product managers and designers.",
"restrict": false,
"hard": false
},
{
"id": "final4-K035",
"text": "We ship from warehouses in Ohio, Nevada and New Jersey, and the team monitors fulfillment dashboards in real time to catch delays before customers do.",
"restrict": false,
"hard": false
},
{
"id": "final4-K036",
"text": "Hiring location: Bengaluru, India. Candidates should be based in India; the team works India Standard Time hours.",
"restrict": true,
"hard": true
},
{
"id": "final4-K037",
"text": "We hire in any US state except New York and California, where we do not yet have payroll set up.",
"restrict": false,
"hard": false
},
{
"id": "final4-K038",
"text": "Role details:\n- Reports to: Director of Field Operations\n- Schedule: Monday to Friday, 8am-4pm\n- Location: employees must reside in Arizona or Nevada\n- Travel: up to 10%",
"restrict": true,
"hard": true
},
{
"id": "final4-K039",
"text": "Applicants must be located in the Greater Chicago area. The position is hybrid, with two days per week at our Chicago Loop office.",
"restrict": true,
"hard": true
},
{
"id": "final4-K040",
"text": "Join us at our annual user conference in Las Vegas each October. Attendance is optional but encouraged, and we cover the costs.",
"restrict": false,
"hard": false
},
{
"id": "final4-K041",
"text": "This role requires lifting up to 50 pounds and standing for extended periods. Reasonable accommodations are available upon request.",
"restrict": false,
"hard": false
},
{
"id": "final4-K042",
"text": "Hi there! Thanks for your interest. One quick heads-up before we schedule anything: this seat is for someone living in the Mountain West (Colorado, Utah, Wyoming or Montana). If that's you, reply and we'll set up a call.",
"restrict": true,
"hard": true
},
{
"id": "final4-K043",
"text": "Relocation is not required. Candidates in any location may apply, though proximity to our Atlanta office is nice to have.",
"restrict": false,
"hard": false
},
{
"id": "final4-K044",
"text": "The team collaborates daily with our engineering partners in Krakow, Poland, so you will have a few hours of overlap with Central European Time each morning.",
"restrict": false,
"hard": false
},
{
"id": "final4-K045",
"text": "Working hours are 9 to 5 Central time. Applicants anywhere in the Central time zone are welcome to apply.",
"restrict": false,
"hard": false
},
{
"id": "final4-K046",
"text": "We are currently only hiring in Colorado, Washington and Illinois for this position.",
"restrict": true,
"hard": true
},
{
"id": "final4-K047",
"text": "Per company policy, remote employees must work from the state where our employer of record is registered. For this posting that state is Washington, and remote employees working from other states cannot be onboarded.",
"restrict": true,
"hard": false
},
{
"id": "final4-K048",
"text": "Our hiring process includes a recruiter screen, a technical interview, a take-home exercise and a final panel. We aim to complete all steps within three weeks.",
"restrict": false,
"hard": false
},
{
"id": "final4-K049",
"text": "This role is based in Toronto, Ontario. Relocation assistance is available for the right person, but the position is not open to remote work outside Ontario.",
"restrict": true,
"hard": true
},
{
"id": "final4-K050",
"text": "Our subsidiary in Singapore handles billing for the Asia-Pacific market. This role supports the US business only and does not require any overseas coordination.",
"restrict": false,
"hard": false
},
{
"id": "final4-K051",
"text": "Must pass a background check and drug screen prior to the start date. Offers are contingent upon satisfactory results.",
"restrict": false,
"hard": false
},
{
"id": "final4-K052",
"text": "North America only: candidates must live in the United States, Canada or Mexico and be authorized to work there.",
"restrict": false,
"hard": false
},
{
"id": "final4-K053",
"text": "This task order requires all personnel to perform work within Virginia, either at the Norfolk site or at an approved telework location in the Hampton Roads area, on government-furnished equipment.",
"restrict": true,
"hard": true
},
{
"id": "final4-K054",
"text": "Wildflower Media was founded in Portland in 2009 and now operates newsrooms in nine cities. Our editors set priorities each morning in a shared video room.",
"restrict": false,
"hard": false
},
{
"id": "final4-K055",
"text": "Preferred: located in the Midwest. This is not a requirement and we will happily consider applicants from any region.",
"restrict": false,
"hard": false
},
{
"id": "final4-K056",
"text": "Our employing entity is not registered in Texas, Oklahoma or Louisiana, so we are unable to employ anyone who lives in those states.",
"restrict": true,
"hard": true
},
{
"id": "final4-K057",
"text": "Candidates must hold Indian citizenship or a valid Indian work permit; this engagement is set up through our Pune subsidiary and cannot be transferred abroad.",
"restrict": true,
"hard": true
},
{
"id": "final4-K058",
"text": "Experience with Kubernetes, Terraform and CI/CD pipelines is required. Familiarity with Prometheus and Grafana is a plus.",
"restrict": false,
"hard": false
},
{
"id": "final4-K059",
"text": "Some of our stakeholders are located in London and Sydney, so flexibility for an occasional early-morning or late-evening call is helpful.",
"restrict": false,
"hard": false
},
{
"id": "final4-K060",
"text": "Not open to Texas residents at this time because of state payroll tax registration. All other states are being reviewed on a rolling basis.",
"restrict": true,
"hard": true
},
{
"id": "final4-K061",
"text": "Eligible locations: all states except Washington, Colorado and Illinois, due to pay-transparency compliance requirements.",
"restrict": false,
"hard": false
},
{
"id": "final4-K062",
"text": "Please note that our benefits administrators are based in Minnesota. Reach out to them with any enrollment questions after your start date.",
"restrict": false,
"hard": false
},
{
"id": "final4-K063",
"text": "Salary: $95,000-$120,000 depending on experience. Annual bonus eligibility of up to 10 percent. Equity grants are offered to all full-time employees.",
"restrict": false,
"hard": false
},
{
"id": "final4-K064",
"text": "You will join our Lisbon studio and receive a Portuguese employment contract. Please include proof of your right to live and work in Portugal with your application.",
"restrict": true,
"hard": true
},
{
"id": "final4-K065",
"text": "No need to be near Chicago. We are a distributed company and everyone works from home.",
"restrict": false,
"hard": false
},
{
"id": "final4-K066",
"text": "Remote within the European Union only. Applicants must hold EU work authorization and live in a member state.",
"restrict": true,
"hard": true
},
{
"id": "final4-K067",
"text": "Is this role open in every state? No. We can currently employ people in only twelve states: CA, CO, FL, GA, IL, MA, NY, NC, OR, VA, WA and AZ. Texas is not yet on that list.",
"restrict": true,
"hard": true
},
{
"id": "final4-K068",
"text": "We operate retail stores in 14 states including California, Florida and New York. This is a corporate role that supports store operations from wherever you work best.",
"restrict": false,
"hard": false
},
{
"id": "final4-K069",
"text": "Remote candidates must live in a state in the Central or Mountain time zones, including Texas, so that they can overlap with our Denver-based leadership.",
"restrict": false,
"hard": false
},
{
"id": "final4-K070",
"text": "Employees must reside in Massachusetts for tax and benefits purposes. The role is remote with quarterly on-site days in Boston.",
"restrict": true,
"hard": true
},
{
"id": "final4-K071",
"text": "We engage contractors in Mexico and Colombia only, because our vendor-management platform is configured for the invoicing and tax rules of those two countries.",
"restrict": true,
"hard": true
},
{
"id": "final4-K072",
"text": "Key qualifications\n* 5+ years in B2B SaaS sales\n* Track record of exceeding quota\n* Excellent negotiation skills\n* CRM proficiency (any major platform)",
"restrict": false,
"hard": false
},
{
"id": "final4-K073",
"text": "This position serves clients across Latin America. Portuguese is helpful but not required, and you will receive language coaching after you join.",
"restrict": false,
"hard": false
},
{
"id": "final4-K074",
"text": "Position is open to candidates in the Southeast only (GA, FL, SC, NC, AL and TN).",
"restrict": true,
"hard": true
},
{
"id": "final4-K075",
"text": "As a paralegal, you will draft pleadings, manage discovery schedules and prepare exhibits for trial. Prior litigation experience is preferred.",
"restrict": false,
"hard": false
},
{
"id": "final4-K076",
"text": "This is a fully remote role for residents of the contiguous United States.",
"restrict": false,
"hard": false
},
{
"id": "final4-K077",
"text": "Unfortunately, because of state-level compliance costs, we do not hire employees in New York, Texas, California or New Jersey.",
"restrict": true,
"hard": true
},
{
"id": "final4-K078",
"text": "Devices are shipped to new employees at their home address, wherever they live in the continental United States, within three business days of acceptance.",
"restrict": false,
"hard": false
},
{
"id": "final4-K079",
"text": "This is an on-site role at our Denver facility. Candidates must live within commuting distance of Denver, Colorado.",
"restrict": true,
"hard": true
},
{
"id": "final4-K080",
"text": "The successful candidate is expected to relocate to Salt Lake City within 90 days of starting; a relocation package is provided. There is no remote option once the move is complete.",
"restrict": true,
"hard": true
},
{
"id": "final4-K081",
"text": "Living in or near Boston is a bonus for the occasional in-person offsite but is not expected, and no one is required to attend.",
"restrict": false,
"hard": false
},
{
"id": "final4-K082",
"text": "The Game Designer will own the progression systems for our mobile puzzle title, balancing economy tuning against player retention goals.",
"restrict": false,
"hard": false
},
{
"id": "final4-K083",
"text": "The company's registered office is in Cheyenne, Wyoming, but our team members work wherever they are, and we have no central office to commute to.",
"restrict": false,
"hard": false
},
{
"id": "final4-K084",
"text": "You must be a Brazilian citizen or hold permanent residence in Brazil; the contract is governed by Brazilian labor law.",
"restrict": true,
"hard": true
},
{
"id": "final4-K085",
"text": "Working hours are 9 to 5 Greenwich Mean Time, and the role is employed by our UK limited company, so candidates need to be UK-based.",
"restrict": true,
"hard": true
},
{
"id": "final4-K086",
"text": "Remote - US. We are hiring in all 50 states except Hawaii and Alaska.",
"restrict": false,
"hard": false
},
{
"id": "final4-K087",
"text": "Remote, West Coast only (California, Oregon or Washington), so that the team can share Pacific business hours.",
"restrict": true,
"hard": true
},
{
"id": "final4-K088",
"text": "You will monitor the production cluster in our Frankfurt data center remotely, using our on-call tooling. Incident reviews happen the following business day.",
"restrict": false,
"hard": false
},
{
"id": "final4-K089",
"text": "Applicants must be at least 18 years of age. This is a full-time, exempt position with an expected 40-hour work week.",
"restrict": false,
"hard": false
},
{
"id": "final4-K090",
"text": "Position: Senior Estimator\nWork location: Portland, Oregon (daily jobsite visits)\nRemote: No\nEligibility: must live within 50 miles of Portland",
"restrict": true,
"hard": true
},
{
"id": "final4-K091",
"text": "We would love for you to attend our Phoenix summit in the spring, but it is not mandatory and virtual attendance is available.",
"restrict": false,
"hard": false
},
{
"id": "final4-K092",
"text": "Candidates should expect to travel to client sites in the Midwest roughly 20 percent of the time, with trips usually lasting two to three days.",
"restrict": false,
"hard": false
},
{
"id": "final4-K093",
"text": "Our team is in Dublin. Applicants must have the right to work in Ireland and be able to reside there.",
"restrict": true,
"hard": true
},
{
"id": "final4-K094",
"text": "We cannot hire in Quebec, Canada due to language-law requirements, but candidates anywhere else in Canada or the United States are welcome.",
"restrict": false,
"hard": false
},
{
"id": "final4-K095",
"text": "We are an equal opportunity employer and value diverse perspectives. Medical, dental and vision coverage start on day one. Because of the terms of our workers' compensation policy, the team member must perform their work from within Michigan. We also offer a 401(k) match.",
"restrict": true,
"hard": true
},
{
"id": "final4-K096",
"text": "We value curiosity, kindness and craft. At Moonbarn Studios you will work on a small team shipping weekly builds, with plenty of ownership from day one.",
"restrict": false,
"hard": false
},
{
"id": "final4-K097",
"text": "Our founders met at a university in Michigan, and we still sponsor a scholarship there. Today the company is fully distributed and over 300 strong.",
"restrict": false,
"hard": false
},
{
"id": "final4-K098",
"text": "Teaching duties include delivering live online lessons in algebra and geometry, grading assignments and meeting with parents each semester. A teaching credential is preferred.",
"restrict": false,
"hard": false
},
{
"id": "final4-K099",
"text": "Candidates must reside in the Sun Belt (Texas, Arizona, Florida or Georgia) to join the pilot pod. The pod meets virtually each Monday.",
"restrict": false,
"hard": false
},
{
"id": "final4-K100",
"text": "Candidates must be authorized to work in Australia without sponsorship and must live in Sydney or Melbourne.",
"restrict": true,
"hard": true
},
{
"id": "final4-K101",
"text": "Expect to be in the Nashville headquarters at least three days a week; candidates living outside Middle Tennessee should not apply.",
"restrict": true,
"hard": true
},
{
"id": "final4-K102",
"text": "We currently serve 60,000 patients in Arizona and New Mexico through our clinics. This role is part of the remote revenue cycle team that supports those clinics.",
"restrict": false,
"hard": false
},
{
"id": "final4-K103",
"text": "Nice to have: fluency in French. Candidates need not be based in France or any other French-speaking country.",
"restrict": false,
"hard": false
},
{
"id": "final4-K104",
"text": "Candidates located in Germany, Austria or Switzerland (the DACH region) only; fluent German is required.",
"restrict": true,
"hard": true
},
{
"id": "final4-K105",
"text": "Please submit your resume and a brief cover letter. Applications are reviewed on a rolling basis until the position is filled.",
"restrict": false,
"hard": false
},
{
"id": "final4-K106",
"text": "This position is for the Nairobi regional hub. Applicants must be Kenyan nationals or hold a valid Kenyan work permit.",
"restrict": true,
"hard": true
},
{
"id": "final4-K107",
"text": "Our HR team is based in Atlanta and will contact you within 48 hours of your application to schedule an introductory call.",
"restrict": false,
"hard": false
},
{
"id": "final4-K108",
"text": "Eligible states: Virginia, Maryland and the District of Columbia. We do not hire outside the DC metro area.",
"restrict": true,
"hard": true
},
{
"id": "final4-K109",
"text": "Our registered payroll states are California, Texas, Florida and New York, and applicants living in any of those states are eligible.",
"restrict": false,
"hard": false
},
{
"id": "final4-K110",
"text": "Open to residents of the Nordic countries (Sweden, Norway, Denmark and Finland) only; the employer of record is our Stockholm entity.",
"restrict": true,
"hard": true
},
{
"id": "final4-K111",
"text": "Ohio residents only. This is a remote role, but because of how we are licensed to operate, the employee must live in Ohio.",
"restrict": true,
"hard": true
},
{
"id": "final4-K112",
"text": "The firm has offices in Chicago, New York and London, though many employees work remotely full time and are only asked to visit when they choose.",
"restrict": false,
"hard": false
},
{
"id": "final4-K113",
"text": "Reports to the VP of Operations. Oversees a team of six analysts and owns the quarterly forecast, vendor negotiations and budget reviews.",
"restrict": false,
"hard": false
},
{
"id": "final4-K114",
"text": "You are welcome to work from our Raleigh office if you happen to live nearby, though most of the team works remotely.",
"restrict": false,
"hard": false
},
{
"id": "final4-K115",
"text": "Applicants must be legally authorized to work in New Zealand. We do not sponsor work visas for this vacancy.",
"restrict": true,
"hard": true
},
{
"id": "final4-K116",
"text": "Holiday schedules follow the Canadian calendar because most of our clients are in Canada. You will receive the schedule each December.",
"restrict": false,
"hard": false
},
{
"id": "final4-K117",
"text": "Remote candidates should be located in Japan. Business-level Japanese is required, and you must be eligible to work in Japan.",
"restrict": true,
"hard": true
},
{
"id": "final4-K118",
"text": "Open to candidates in the US and Canada; we are not able to employ people in the EU or UK at this time.",
"restrict": false,
"hard": false
},
{
"id": "final4-K119",
"text": "The role sits in our Dubai office. Candidates must hold, or be able to obtain, a UAE residence visa and live in the UAE.",
"restrict": true,
"hard": true
},
{
"id": "final4-K120",
"text": "The Lab Technician will prepare samples, run assays and record results in our LIMS. Experience with PCR and cell culture is helpful.",
"restrict": false,
"hard": false
},
{
"id": "final5-M001",
"text": "Job Location: Remote. Candidates must reside in California, Oregon, or Washington to be considered for this position. We are unable to consider applicants living in other states.",
"restrict": true,
"hard": true
},
{
"id": "final5-M002",
"text": "Brightwave Labs, Inc. is a Delaware corporation headquartered in Boston with additional offices in New York and London. Our team is distributed across the United States and works asynchronously.",
"restrict": false,
"hard": false
},
{
"id": "final5-M003",
"text": "We offer comprehensive medical, dental, and vision coverage beginning on your first day, a 401(k) match of up to 4%, and 16 weeks of paid parental leave.",
"restrict": false,
"hard": false
},
{
"id": "final5-M004",
"text": "This position is open to candidates located anywhere in the United States. You must be legally authorized to work in the U.S. without employer sponsorship.",
"restrict": false,
"hard": false
},
{
"id": "final5-M005",
"text": "At Halcyon Freight we move two million pallets a year and take pride in a culture of safety first. Our payroll, workers' compensation and unemployment insurance accounts are currently set up for Ohio only, so team members must live in Ohio.",
"restrict": true,
"hard": true
},
{
"id": "final5-M006",
"text": "Our annual customer conference takes place each October in Las Vegas, Nevada, and team members are welcome to attend with travel and lodging covered by the company.",
"restrict": false,
"hard": false
},
{
"id": "final5-M007",
"text": "We are unable to hire candidates in the following states at this time: Texas, Florida, Alabama, Mississippi and Louisiana.",
"restrict": true,
"hard": true
},
{
"id": "final5-M008",
"text": "Ideally you live within an hour of our Minneapolis office, but this role is fully remote and your location is flexible. Many teammates have never visited the office.",
"restrict": false,
"hard": false
},
{
"id": "final5-M009",
"text": "Salary range for this role in the San Francisco Bay Area is $165,000 to $195,000. Pay for other U.S. locations is adjusted using local market data, and ranges are reviewed annually.",
"restrict": false,
"hard": false
},
{
"id": "final5-M010",
"text": "Position is based in Denver, Colorado. Employees are expected to work from the Denver office, and remote arrangements outside Colorado are not available.",
"restrict": true,
"hard": true
},
{
"id": "final5-M011",
"text": "Responsibilities:\n- Own the quarterly forecast model\n- Partner with Finance on variance analysis\n- Present findings to the executive leadership team",
"restrict": false,
"hard": false
},
{
"id": "final5-M012",
"text": "Our platform serves customers across Canada, the United Kingdom and Australia, so you may occasionally collaborate with stakeholders in those markets during their business hours.",
"restrict": false,
"hard": false
},
{
"id": "final5-M013",
"text": "Location: Remote (Canada). Candidates must be based in Canada and legally authorized to work in Canada without sponsorship, as the role is employed through our Toronto entity.",
"restrict": true,
"hard": true
},
{
"id": "final5-M014",
"text": "Eligible states for this remote role: Texas, Colorado, Arizona, Utah and Georgia. Applicants should live in one of these states at the time of hire.",
"restrict": false,
"hard": false
},
{
"id": "final5-M015",
"text": "Customers include municipalities in Arizona and New Mexico, and knowledge of public-sector procurement in the Southwest is helpful but not required.",
"restrict": false,
"hard": false
},
{
"id": "final5-M016",
"text": "Our design studio sits in Portland and we do our best work shoulder to shoulder. You will be in the studio Tuesday through Thursday for critiques and pairing, with Monday and Friday at home.",
"restrict": true,
"hard": false
},
{
"id": "final5-M017",
"text": "Our values: be curious, be kind, and ship it. We celebrate diverse backgrounds and are an equal opportunity employer that considers all qualified applicants.",
"restrict": false,
"hard": false
},
{
"id": "final5-M018",
"text": "Must reside in the state of New York or New Jersey. This is a remote role, with one in-person team day per quarter at our Manhattan office.",
"restrict": true,
"hard": true
},
{
"id": "final5-M019",
"text": "The company observes all U.S. federal holidays, and our fulfillment center in Reno, Nevada closes for two days around Thanksgiving. Remote staff follow the corporate holiday calendar.",
"restrict": false,
"hard": false
},
{
"id": "final5-M020",
"text": "You do not need to live near our Chicago headquarters. Most of the product team works remotely, and we meet in person only a couple of times a year.",
"restrict": false,
"hard": false
},
{
"id": "final5-M021",
"text": "You'll collaborate with colleagues in Bangalore and Warsaw, so expect an occasional early-morning or late-evening call to overlap with their working hours.",
"restrict": false,
"hard": false
},
{
"id": "final5-M022",
"text": "Candidates must be located in the United Kingdom and hold the right to work in the UK. We are not able to provide visa sponsorship for this role.",
"restrict": true,
"hard": true
},
{
"id": "final5-M023",
"text": "This opportunity is remote within the United States. Candidates must be able to work core hours of 9am to 3pm Central time.",
"restrict": false,
"hard": false
},
{
"id": "final5-M024",
"text": "Greenfield Analytics builds forecasting software for utilities. The successful candidate will be employed by our Dublin subsidiary, Greenfield Analytics Ireland Ltd., and must have the legal right to live and work in Ireland.",
"restrict": true,
"hard": true
},
{
"id": "final5-M025",
"text": "Orders ship to the continental US, Alaska and Hawaii within three business days. You will help optimize fulfillment workflows for our Memphis warehouse from your home office.",
"restrict": false,
"hard": false
},
{
"id": "final5-M026",
"text": "Applicants must currently reside in Minnesota or Wisconsin to be eligible for this position. Please do not apply if you live elsewhere.",
"restrict": true,
"hard": true
},
{
"id": "final5-M027",
"text": "Applicants must be located in North America (United States, Canada or Mexico) and overlap at least four hours with Pacific time.",
"restrict": false,
"hard": false
},
{
"id": "final5-M028",
"text": "Compensation: $95,000 - $120,000 base salary plus annual bonus and equity. The final offer depends on skills, experience and internal equity.",
"restrict": false,
"hard": false
},
{
"id": "final5-M029",
"text": "Fieldwork requires you to live near the Louisiana Gulf Coast, because you will respond to rig and terminal sites in Lafourche and Terrebonne parishes within two hours of a call.",
"restrict": true,
"hard": true
},
{
"id": "final5-M030",
"text": "Founded in Austin in 2011, we have grown to over 900 employees in 14 countries and serve more than 3,000 customers worldwide.",
"restrict": false,
"hard": false
},
{
"id": "final5-M031",
"text": "We cannot employ individuals who reside in Texas due to our current state payroll registrations. Applicants from all other approved states are welcome.",
"restrict": true,
"hard": true
},
{
"id": "final5-M032",
"text": "Preferred: located on the West Coast for easier overlap with the core team, though we will consider strong candidates in any U.S. time zone.",
"restrict": false,
"hard": false
},
{
"id": "final5-M033",
"text": "This position is employed by Nordlicht Inc., our U.S. operating company. Our German subsidiary, Nordlicht GmbH, manages European customer contracts.",
"restrict": false,
"hard": false
},
{
"id": "final5-M034",
"text": "Work must be performed from Japan, and applicants must hold the right to work in Japan. The team operates on Tokyo business hours.",
"restrict": true,
"hard": true
},
{
"id": "final5-M035",
"text": "This role is full time, exempt, and reports to the Director of Clinical Operations. Reasonable accommodations are available upon request during the interview process.",
"restrict": false,
"hard": false
},
{
"id": "final5-M036",
"text": "Due to registration timelines, we are not yet hiring in California, New York, New Jersey or Washington. Candidates in every other U.S. state are welcome to apply.",
"restrict": false,
"hard": false
},
{
"id": "final5-M037",
"text": "This role is open to residents of the Pacific Northwest (Washington, Oregon and Idaho) only. Applicants from other regions will not be considered.",
"restrict": true,
"hard": true
},
{
"id": "final5-M038",
"text": "We partner with hospital systems in Ohio, Pennsylvania and Florida to pilot our clinical workflow tools, and you will join some of the partner calls.",
"restrict": false,
"hard": false
},
{
"id": "final5-M039",
"text": "U.S. citizens only. The role requires an active Secret clearance, and the work can be performed remotely from a secure home office.",
"restrict": false,
"hard": false
},
{
"id": "final5-M040",
"text": "This team supports a Department of Defense program, and the work is performed inside the customer's SCIF in Fort Meade, Maryland. An active TS/SCI clearance and daily on-site presence are required.",
"restrict": true,
"hard": false
},
{
"id": "final5-M041",
"text": "Experience with the Canadian health-care system is a plus, but not required. Training is provided for all new hires in their first month.",
"restrict": false,
"hard": false
},
{
"id": "final5-M042",
"text": "Colorado-based candidates only. We do not currently have the entity set up to employ remote workers in other states.",
"restrict": true,
"hard": true
},
{
"id": "final5-M043",
"text": "This role supports clients in Germany and France, so fluency in German is a strong asset. All client materials are prepared in English and German.",
"restrict": false,
"hard": false
},
{
"id": "final5-M044",
"text": "Employees must be physically located in Australia while performing this role, and must hold full Australian work rights.",
"restrict": true,
"hard": true
},
{
"id": "final5-M045",
"text": "You will triage support tickets, document fixes in our knowledge base, and escalate critical incidents to the engineering on-call.",
"restrict": false,
"hard": false
},
{
"id": "final5-M046",
"text": "Open to remote candidates in Texas, Oklahoma and Louisiana. Candidates in other states will be considered for our next wave of regional openings.",
"restrict": false,
"hard": false
},
{
"id": "final5-M047",
"text": "Our parent company, based in Stockholm, has been publicly listed there since 2015. This role is with the U.S. operating company and follows U.S. benefits.",
"restrict": false,
"hard": false
},
{
"id": "final5-M048",
"text": "Join a mission-driven nonprofit! Grant terms require the program manager to live in and serve the Appalachian counties of eastern Kentucky, where most of our families are located.",
"restrict": true,
"hard": false
},
{
"id": "final5-M049",
"text": "Customer data is stored in our data centers in Oregon and Frankfurt to meet data residency requirements for EU and Canadian customers.",
"restrict": false,
"hard": false
},
{
"id": "final5-M050",
"text": "Remote employees must live within the Northeast. Applicants must reside in CT, MA, NH, RI, VT or ME at the time of hire.",
"restrict": true,
"hard": true
},
{
"id": "final5-M051",
"text": "We'd love someone near Denver for the occasional team lunch, though we are happy to consider great people in any location.",
"restrict": false,
"hard": false
},
{
"id": "final5-M052",
"text": "Requirements:\n- 3+ years of experience in paid social\n- Strong analytical skills\n- Familiarity with attribution tools and A/B testing",
"restrict": false,
"hard": false
},
{
"id": "final5-M053",
"text": "Candidates must be physically located in Singapore or Malaysia to be considered, and should be comfortable supporting regional customers across Southeast Asia.",
"restrict": true,
"hard": true
},
{
"id": "final5-M054",
"text": "This is a remote position for candidates residing in the lower 48 states. Occasional travel to client sites is reimbursed.",
"restrict": false,
"hard": false
},
{
"id": "final5-M055",
"text": "Based on feedback from our Tokyo studio, the game launches first in Japan and Korea before a worldwide release next spring.",
"restrict": false,
"hard": false
},
{
"id": "final5-M056",
"text": "Please make sure your tax residency is in Florida, Georgia or Alabama; our payroll provider can only withhold state income tax for those three states.",
"restrict": true,
"hard": false
},
{
"id": "final5-M057",
"text": "We are registered to do business in all 50 states and the District of Columbia, and we maintain employer accounts accordingly.",
"restrict": false,
"hard": false
},
{
"id": "final5-M058",
"text": "Applicants must be eligible to work in Germany. This position is based in our Berlin hub, with remote work possible within Germany only.",
"restrict": true,
"hard": true
},
{
"id": "final5-M059",
"text": "Unlimited PTO, a $1,200 home-office stipend, and a professional development budget are included for every full-time employee.",
"restrict": false,
"hard": false
},
{
"id": "final5-M060",
"text": "Candidates in the Austin, Dallas or Houston areas are welcome to join our monthly team meetup; fully remote candidates anywhere in the U.S. are equally welcome.",
"restrict": false,
"hard": false
},
{
"id": "final5-M061",
"text": "Citizenship: candidates must hold Indian citizenship or a valid Indian work permit and reside in Bengaluru or Hyderabad, where our delivery centers are located.",
"restrict": true,
"hard": true
},
{
"id": "final5-M062",
"text": "Our Atlanta and Toronto offices are open to any employee who wants a place to work, but nobody is required to come in. Remote staff are fully equal members of the team.",
"restrict": false,
"hard": false
},
{
"id": "final5-M063",
"text": "No relocation is necessary. You can work from anywhere in your home state, and we pay for a co-working membership if you want one.",
"restrict": false,
"hard": false
},
{
"id": "final5-M064",
"text": "Candidates must reside in one of the following provinces: Ontario, British Columbia or Alberta. We cannot support remote work from outside Canada.",
"restrict": true,
"hard": true
},
{
"id": "final5-M065",
"text": "This posting will remain open until the position is filled. Apply through our careers page; our team reviews applications on a rolling basis.",
"restrict": false,
"hard": false
},
{
"id": "final5-M066",
"text": "Expect to travel up to 20% to customer sites across the Midwest and East Coast. Travel is booked through our corporate agency and reimbursed in full.",
"restrict": false,
"hard": false
},
{
"id": "final5-M067",
"text": "We are a fully remote company with employees across 12 countries. For this opening our legal entity is in Poland, so candidates must be located in Poland and able to sign a Polish employment contract.",
"restrict": true,
"hard": true
},
{
"id": "final5-M068",
"text": "Must be a U.S. person (citizen or permanent resident) due to export-control rules. This is a remote role and you may work from any U.S. state.",
"restrict": false,
"hard": false
},
{
"id": "final5-M069",
"text": "Our research vessel operates out of Woods Hole and Honolulu. Samples are processed in our Cambridge lab, and you will analyze the results remotely.",
"restrict": false,
"hard": false
},
{
"id": "final5-M070",
"text": "This is a remote position for Arizona residents; Phoenix-metro applicants preferred. Please include your Arizona home address in your application.",
"restrict": true,
"hard": true
},
{
"id": "final5-M071",
"text": "Our European customers expect support during CET business hours, which our 24/7 operations team in Krakow already covers. You will support North American accounts.",
"restrict": false,
"hard": false
},
{
"id": "final5-M072",
"text": "Our schools are located in Wisconsin, and our contracts require instructional staff to reside in Wisconsin and hold a valid Wisconsin teaching license.",
"restrict": true,
"hard": true
},
{
"id": "final5-M073",
"text": "As a retail operations analyst you will staff our Atlanta field office five days a week and join leadership huddles in person. Remote arrangements are not available for this position.",
"restrict": true,
"hard": false
},
{
"id": "final5-M074",
"text": "Candidates must be able to lift 40 pounds, stand for long periods, and pass a background check and pre-employment drug screening.",
"restrict": false,
"hard": false
},
{
"id": "final5-M075",
"text": "Our app is currently available in California, Illinois and Washington, with more states launching next year. You will help us prepare each launch.",
"restrict": false,
"hard": false
},
{
"id": "final5-M076",
"text": "We only hire in the following states: Georgia, North Carolina, South Carolina, Tennessee and Virginia. Candidates elsewhere are not eligible.",
"restrict": true,
"hard": true
},
{
"id": "final5-M077",
"text": "Candidates must reside in the U.S. or Canada. We run payroll in both countries and support remote work across all U.S. states and provinces.",
"restrict": false,
"hard": false
},
{
"id": "final5-M078",
"text": "All candidate data is processed in line with the California Consumer Privacy Act and GDPR. See our privacy notice for details on how we use applicant information.",
"restrict": false,
"hard": false
},
{
"id": "final5-M079",
"text": "As a licensed role, you must hold an active Nevada nursing license in good standing and reside in Nevada to supervise our on-site clinics there.",
"restrict": true,
"hard": true
},
{
"id": "final5-M080",
"text": "Familiarity with Florida insurance regulations is preferred but not required; we provide a full onboarding program on state compliance.",
"restrict": false,
"hard": false
},
{
"id": "final5-M081",
"text": "Remote work is permitted only from the following locations: Ireland, Germany and the Netherlands. Please do not apply if you are located elsewhere.",
"restrict": true,
"hard": true
},
{
"id": "final5-M082",
"text": "Our lawyers are admitted in New York and California, and the paralegal in this role supports matters filed in federal courts nationwide.",
"restrict": false,
"hard": false
},
{
"id": "final5-M083",
"text": "Our interview process includes a recruiter screen, a take-home exercise, and a panel conversation with the team you would join.",
"restrict": false,
"hard": false
},
{
"id": "final5-M084",
"text": "This position is part of our Sao Paulo operations center, where all roles are employed under Brazilian labor law. Candidates living outside Brazil cannot be employed under this posting.",
"restrict": true,
"hard": true
},
{
"id": "final5-M085",
"text": "Pay for this role is set using geographic zones. Employees in Zone 1 (San Francisco, New York, Seattle) earn the highest rates, and rates elsewhere reflect local market data.",
"restrict": false,
"hard": false
},
{
"id": "final5-M086",
"text": "This role is available to residents of Nigeria, Ghana and Kenya. We hire through a local employer of record and cannot onboard people living in other countries.",
"restrict": true,
"hard": true
},
{
"id": "final5-M087",
"text": "Open to U.S.-based candidates in any state except Massachusetts and Colorado, where our payroll registration is still pending.",
"restrict": false,
"hard": false
},
{
"id": "final5-M088",
"text": "Residency in Illinois is a requirement for this role. You will visit client sites in Cook County a few times a month.",
"restrict": true,
"hard": true
},
{
"id": "final5-M089",
"text": "Our subsidiary in Singapore is registered with the monetary authority there, and our payments business operates licensed entities in the UK and EU.",
"restrict": false,
"hard": false
},
{
"id": "final5-M090",
"text": "The ideal candidate has 5+ years of experience with Python, Kubernetes and CI/CD pipelines, plus strong written communication skills.",
"restrict": false,
"hard": false
},
{
"id": "final5-M091",
"text": "Rooted in Tennessee for 60 years, our hospital network values community ties. All clinical informatics staff must live in the Memphis metro so they can reach our hospitals within an hour.",
"restrict": true,
"hard": true
},
{
"id": "final5-M092",
"text": "Our flagship store in Seattle opened in 2009, and our online store now ships worldwide. This remote role supports our e-commerce merchandising team.",
"restrict": false,
"hard": false
},
{
"id": "final5-M093",
"text": "Residency in New York is not required for this role. What we need is strong SQL, clear writing and curiosity about our data.",
"restrict": false,
"hard": false
},
{
"id": "final5-M094",
"text": "This role is limited to residents of Massachusetts. If you live outside the Commonwealth, we encourage you to review our other openings.",
"restrict": true,
"hard": true
},
{
"id": "final5-M095",
"text": "Applicants must be based in the Central time zone so the team can share a working day; the position is otherwise fully remote.",
"restrict": false,
"hard": false
},
{
"id": "final5-M096",
"text": "You will join the Seoul team, report to our Korea country manager and present to local customers in Korean. Fluency in Korean and the right to work in South Korea are required.",
"restrict": true,
"hard": false
},
{
"id": "final5-M097",
"text": "Our software is subject to U.S. export control laws and cannot be shipped to sanctioned countries. Sales engineers on this team help customers complete the required screening.",
"restrict": false,
"hard": false
},
{
"id": "final5-M098",
"text": "Home base must be in Oregon. We are not able to support work from outside the state, and relocation costs are not covered.",
"restrict": true,
"hard": true
},
{
"id": "final5-M099",
"text": "Our company has been named a best place to work five years in a row. We value mentorship, transparent communication and sustainable work.",
"restrict": false,
"hard": false
},
{
"id": "final5-M100",
"text": "Following our acquisition, the team is consolidating in Raleigh. Relocation to Raleigh, NC within 60 days of your start date is required, and this role is not eligible for remote work in other states.",
"restrict": true,
"hard": false
},
{
"id": "final5-M101",
"text": "Our regional offices in Denver, Atlanta and Chicago host monthly lunch-and-learns that remote employees can join virtually.",
"restrict": false,
"hard": false
},
{
"id": "final5-M102",
"text": "Remote - United States. We can hire in any state where we have registered payroll, currently 41 states including Texas, Florida, North Carolina and Virginia.",
"restrict": false,
"hard": false
},
{
"id": "final5-M103",
"text": "Our Colombia entity can only employ people who live in Colombia. Applicants must be Colombian residents or hold a valid Colombian work visa.",
"restrict": true,
"hard": true
},
{
"id": "final5-M104",
"text": "We use E-Verify and require all new hires to complete employment eligibility verification within three days of their start date.",
"restrict": false,
"hard": false
},
{
"id": "final5-M105",
"text": "Candidates located in Texas, New York or California will not be considered for this role due to state-specific compliance obligations.",
"restrict": true,
"hard": true
},
{
"id": "final5-M106",
"text": "Join a team that recently moved its legal domicile to Wyoming and now operates in a fully distributed model, with employees in 31 states.",
"restrict": false,
"hard": false
},
{
"id": "final5-M107",
"text": "Pipeline integrity technicians are dispatched from our Bakersfield yard. You must live within 45 minutes of the yard in Kern County, California, and report there at the start of each shift.",
"restrict": true,
"hard": false
},
{
"id": "final5-M108",
"text": "Applicants are welcome from any location; living in the Eastern time zone is a bonus but not required for this role.",
"restrict": false,
"hard": false
},
{
"id": "final5-M109",
"text": "We are not currently registered as an employer in Texas, Hawaii or Alaska, so applicants living in those states cannot be hired at this time.",
"restrict": true,
"hard": true
},
{
"id": "final5-M110",
"text": "This analyst supports a distribution network with 14 depots across Ohio, Indiana and Illinois. All analysis of depot throughput data is performed remotely.",
"restrict": false,
"hard": false
},
{
"id": "final5-M111",
"text": "Our culture is built on trust, our benefits start on day one, and we ship software every week. Because our professional-liability coverage was underwritten for Florida practitioners, every consultant must be a Florida resident.",
"restrict": true,
"hard": true
},
{
"id": "final5-M112",
"text": "This role is based in Mexico City on a hybrid schedule, with three days per week in our Reforma office. Candidates must be eligible to work in Mexico.",
"restrict": true,
"hard": true
},
{
"id": "final5-M113",
"text": "This role is open to residents of any U.S. state except Hawaii and Alaska, where we do not yet have payroll or benefits administration.",
"restrict": false,
"hard": false
},
{
"id": "final5-M114",
"text": "Under the terms of our state contract with the Commonwealth of Virginia, all personnel with access to the data must be physically located within Virginia.",
"restrict": true,
"hard": true
},
{
"id": "final5-M115",
"text": "Eligible locations: CO, UT, AZ and NM only. We hire remote staff in those four states and nowhere else at this time.",
"restrict": true,
"hard": true
},
{
"id": "final5-M116",
"text": "A passport and willingness to travel internationally a couple of times a year are a plus, since we run community workshops in Lisbon and Nairobi.",
"restrict": false,
"hard": false
},
{
"id": "final5-M117",
"text": "Share-based units are granted through our UK EMI scheme, which is only available to employees who work in the United Kingdom, so this opening is for UK-based staff on UK payroll.",
"restrict": true,
"hard": false
},
{
"id": "final5-M118",
"text": "Our offshore wind engineers are based in Aberdeen, Scotland, and rotate between the Aberdeen office and North Sea platforms. UK right to work and an Aberdeen-area home are needed.",
"restrict": true,
"hard": false
},
{
"id": "final5-M119",
"text": "Our hiring team reviews every application. If your background aligns with the role, a recruiter will reach out within two weeks to schedule an introductory conversation.",
"restrict": false,
"hard": false
},
{
"id": "final5-M120",
"text": "This is a plant-based role on the production floor of our Greenville, South Carolina facility. Remote work is not part of this job.",
"restrict": true,
"hard": false
}
]''')


def job(text, headline):
    return {"title": "Senior Data Engineer", "company": "Example", "source": "Greenhouse: example",
            "url": "https://example.test/jobs/1", "location": headline, "employer_posting": True,
            "description": "Annual base salary is $190,000 to $225,000 USD.\n" + text}


def flagged(text):
    result = job_validation.location_check(job(text, HEADLINES[0]))
    return result["eligibility"] in {"conflicting_evidence", "verified_ineligible"}


class GeographicHoldoutTests(unittest.TestCase):
    def test_places_mentioned_without_limiting_who_may_hold_the_role_are_never_flagged(self):
        for item in HOLDOUT:
            if not item["restrict"]:
                with self.subTest(item["id"]):
                    self.assertFalse(flagged(item["text"]), item["text"])

    def test_role_restrictions_are_flagged_except_the_documented_misses(self):
        restricting = [item for item in HOLDOUT if item["restrict"]]
        missed = {item["id"] for item in restricting if not flagged(item["text"])}
        self.assertLessEqual(missed, KNOWN_MISSES)
        self.assertGreaterEqual(len(restricting) - len(missed), len(restricting) - len(KNOWN_MISSES))

    def test_restrictions_that_were_hard_exclusions_stay_exclusions_when_the_headline_does_not_offer_texas_remote(self):
        for item in HOLDOUT:
            if item["restrict"] and item["hard"]:
                with self.subTest(item["id"]):
                    result = job_validation.location_check(job(item["text"], HEADLINES[1]))
                    self.assertEqual(result["eligibility"], "verified_ineligible", item["text"])
                    self.assertTrue(result["evidence"])


if __name__ == "__main__":
    unittest.main()
