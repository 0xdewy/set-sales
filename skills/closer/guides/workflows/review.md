# Call Reviews, Personas, Arena & Roleplay

Read this guide only when the rep asks to review a call transcript, mine buyer personas, A/B test playbooks, or practice roleplay.

## Call Teardown (Transcripts → Exact Fixes)
Grade one transcript or a folder of `.json`/`.txt`/`.md` files on the 7-dimension rubric and open the HTML report:
`python3 scripts/closer.py teardown <transcript_or_dir> --html teardown.html --open`

## Mine Real Buyer Personas
Extract real buyer profiles, hidden doubts, and objections from transcripts:
`python3 scripts/closer.py extract-personas <transcript_dir> --out personas.json`

## Playbook Arena (A/B Test Markdown Playbooks)
Pit two or more playbooks against buyer personas and open the comparison report:
`python3 scripts/closer.py arena playbook.md playbook_v2.md --personas personas.json --html arena.html --open`

## Live Rep Roleplay
Only run when the rep explicitly asks to practice:
`python3 scripts/closer.py roleplay qa_toronto_skeptic --personas samples/personas.json`
