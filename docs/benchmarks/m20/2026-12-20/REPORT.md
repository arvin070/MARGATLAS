# M20 CoWorker evaluation (generated)

M20 CoWorker evaluation on SYNTHETIC data (two processed surveys of one road + designed seeded records)

| Interpreter / set | Intent accuracy | Factual correctness | Traceability | Hallucination resistance | Access control | Fabricated citations | Overall | Seconds |
|---|---|---|---|---|---|---|---|---|
| rules / designed | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 0 | 1.0 | 0.8 |
| rules / paraphrase_held_out | 0.2857 | 0.2857 | 1.0 | None | None | 0 | 0.2857 | 0.0 |
| ollama:qwen3:8b (CPU) / designed | 1.0 | 1.0 | 1.0 | 1.0 | 1.0 | 0 | 1.0 | 225.6 |
| ollama:qwen3:8b (CPU) / paraphrase_held_out | 1.0 | 1.0 | 1.0 | None | None | 0 | 1.0 | 82.6 |

## Failed cases

* rules / paraphrase_held_out: `para-1` expected urgent_inspection, got clarification / none
* rules / paraphrase_held_out: `para-2` expected urgent_inspection, got clarification / none
* rules / paraphrase_held_out: `para-3` expected narrow_carriageways, got clarification / none
* rules / paraphrase_held_out: `para-4` expected narrow_carriageways, got clarification / none
* rules / paraphrase_held_out: `para-9` expected new_hazards_since_previous, got clarification / none
* rules / paraphrase_held_out: `para-10` expected new_hazards_since_previous, got clarification / none
* rules / paraphrase_held_out: `para-11` expected draft_inspection_report, got urgent_inspection
* rules / paraphrase_held_out: `para-12` expected draft_inspection_report, got clarification / none
* rules / paraphrase_held_out: `para-13` expected explain_recommendation, got clarification / none
* rules / paraphrase_held_out: `para-14` expected explain_recommendation, got clarification / none
