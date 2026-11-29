# Literature index

Generated from `CSCA_Reading_Tracker.xlsx`, which stays with the thesis documents
rather than in this repository: it also holds third-party papers and supervisor
correspondence that should not be published. This file carries the *derived*
reading context, so a fresh checkout still knows which papers the project rests
on and why.

Regenerate from the tracker; do not hand-edit.

---

## 1. Hybrid Deep Learning Model for Multiple Cache Side Channel Attacks Detection: A Comparative Analysis

**Joshi et al., arXiv (COEP Pune), 2025**  
Tier 1 · status: Read  

*Why read it:* Closest methodological sibling model your collection on this  

*Relevance to this dataset:* Direct template for events + balance + windowing  

*Method notes:* i7-11800H (Tiger Lake), perf, 3 events (LLC-loads, LLC-load-misses, instructions); 30k pts @ 50/50; F+R & P+P on AES & RSA  

<https://arxiv.org/abs/2501.17123>


## 2. A Real Time Cache Side Channel Attack Detection and Mitigation Framework based on Machine Learning

**Ghabbara & Trifa, ICIW 2025**  
Tier 1 · status: Read  

*Why read it:* Gold standard for honest characterization (load conditions, repeats)  

*Relevance to this dataset:* Protocol template: no-load/full-load + repetition  

*Method notes:* i5-1135G7, perf via MSRs, 4 HPC regs @ 50us; 14-feature candidate set reduced by greedy+Pearson; Mastik+Xlate+MiBench; NL/FL x50 runs; RF+XGBoost 96%  

<https://personales.upv.es/thinkmind/dl/conferences/iciw/iciw_2025/iciw_2025_1_10_20022.pdf>


## 3. Real-Time Detection for Cache Side Channel Attack using Performance Counter Monitor

**Cho et al., Applied Sciences (MDPI), 2020**  
Tier 1 · status: Not Started  

*Why read it:* Intel PCM alternative to perf; deliberately avoids cache-miss reliance  

*Relevance to this dataset:* Tooling alternative; false-positive argument  

*Method notes:* Intel Xeon E5-2620 v4; Intel PCM (modified, lighter); 4 counters; F+R, P+P, F+F; ~95% acc; 2% overhead  

<https://doi.org/10.3390/app10030984>


## 4. Cache Side-Channel Attacks Detection for AES Encryption Based on Machine Learning

**Tong et al., ICIC 2024 (Springer LNCS 14875)**  
Tier 1 · status: Not Started  

*Why read it:* Sampling-interval justification + cross-platform accuracy gap  

*Relevance to this dataset:* Justify your sampling interval choice  

*Method notes:* i5-7200U & i7-7700 (Kaby Lake); HPC sampling ~500us; <1% CPU; F+R/P+P/F+F on AES; 97.39% / 99.31%  

<https://link.springer.com/chapter/10.1007/978-981-97-5663-6_6>


## 5. Can We Really Detect Cache Side-Channel Attacks by Monitoring Performance Counters? (SoK)

**Kosasih, Feng, Chuengsatiansup, Yarom, Zhu ACM AsiaCCS 2024**  
Tier 2 · status: Read  

*Why read it:* THE framing paper the field's own critique; answer it, don't ignore it  

*Relevance to this dataset:* Spine of your 'robustness / honest eval' framing  

*Method notes:* SoK critique of HPC-based detection; evaluation shortcomings; questions real-world effectiveness  

<https://dl.acm.org/doi/epdf/10.1145/3634737.3637649>


## 6. There's Always a Bigger Fish: A Clarifying Analysis of a ML-Assisted Side-Channel Attack

**Cook, Drean, Behrens, Yan ISCA 2022**  
Tier 2 · status: Not Started  

*Why read it:* Cautionary tale ML 'cache' signal was actually interrupt-based  

*Relevance to this dataset:* Why you run ablation / isolation experiments  

*Method notes:* Bare metal; isolation experiments show leakage misattributed to cache; ML finds wrong correlation  

<https://people.csail.mit.edu/mengjia/data/2022.ISCA.BiggerFish.pdf>


## 7. Dataset for Machine Learning Based Cache Timing Attacks and Mitigation

**Kalidasan MS Thesis, Virginia Tech, 2024**  
Tier 3 · status: Not Started  

*Why read it:* Only gem5 precedent; justifies NOT going pure-simulation; dataset-as-artifact model  

*Relevance to this dataset:* Justify bare-metal-over-sim; Zenodo release model  

*Method notes:* gem5 (SE+FS); Exec debug flag; SPEC+PARSEC benign; AutoCAT/MACTA RL; F+R; cross-validation  

<https://vtechworks.lib.vt.edu/server/api/core/bitstreams/9babb622-de9b-4ae9-980e-6c057a4ffd32/content>


## 8. Last-Level Cache Side-Channel Attacks Are Feasible in the Modern Public Cloud

**Zhao, Morrison, Fletcher, Torrellas — ASPLOS 2024**  
Tier 3 · status: Not Started  

*Why read it:* Realism grounding what real cloud LLC P+P noise looks like  

*Relevance to this dataset:* Realistic base-rate / noise arguments  

*Method notes:* Bare metal, Google Cloud Run (FaaS), cross-tenant; LLC P+P vs ECDSA; production noise  

<https://arxiv.org/abs/2405.12469>


## 9. A Survey of Side-Channel Attacks in Context of Cache - Taxonomies, Analysis and Mitigation

**Pulkit, Naval, Laxmi (MNIT Jaipur), arXiv 2023**  
Tier 4 · status: Not Started  

*Why read it:* Taxonomy & architecture comparison for background section  

*Relevance to this dataset:* Background + citation trail  

*Method notes:* Survey: microarch, cache hierarchy/replacement/coherence, attack models, detection  

<https://arxiv.org/abs/2312.11094>


## 10. Survey of CPU Cache-Based Side-Channel Attacks: Systematic Analysis, Security Models, and Countermeasures

**Su & Zeng, Security and Communication Networks, 2021**  
Tier 4 · status: Not Started  

*Why read it:* Threat-model framing  

*Relevance to this dataset:* Threat-model framing  

*Method notes:* Survey; security model by vulnerability/cache type/pattern/range; no primary dataset  

<https://doi.org/10.1155/2021/5559552>


## 11. Applied Machine Learning for Analyzing and Defending against Side Channel Threats

**Wang, H. PhD Dissertation (UC), 2022**  
Tier 4 · status: Not Started  

*Why read it:* HPC-detection methodological depth + citation trail  

*Relevance to this dataset:* Depth reference; citation mining  

*Method notes:* Microarch HPCs; real-time + zero-day detection; F+R/F+F/P+P/Spectre/Meltdown/RIDL/ZombieLoad  

<https://escholarship.org/uc/item/43v6p8c5>


## 12. Lightweight Hardware-Based Cache Side-Channel Attack Detection for Edge Devices (Edge-CaSCADe)

**Bhade, Paturel, Sentieys, Sinha ACM TECS 2024**  
Optional · status: Not Started  

*Why read it:* RISC-V / edge angle only if you pursue architecture-generalization  

*Relevance to this dataset:* Only if architecture-generalization angle  

*Method notes:* RISC-V; fine-grained HPC block; F+R/F+F/P+P/Evict+Probe/Prime+Abort; RSA/AES/ECC; MiBench/Embench  

<https://hal.science/hal-04764627v1>


## 13. Deep Learning-Based Detection for Multiple Cache Side-Channel Attacks (FRIME)

**Kim, Hahn, Kim, Shin, Hur IEEE TIFS 2024**  
Optional · status: Not Started  

*Why read it:* Paywalled LSTM multi-attack detector (adds Prime+Abort); verify before citing  

*Relevance to this dataset:* Verify numbers before citing — not primary-verified  

*Method notes:* Intel + TSX events (Prime+Abort); F+R/P+P/Prime+Abort; MLP/RNN/LSTM; 98.81% / 85.33% (3rd-party sourced)  

<https://doi.org/10.1109/TIFS.2023.3340088>


## 13. Hey, You, Get Off of My Cloud:Exploring Information Leakage inThird-Party Compute Clouds

Optional · status: Not Started  

*Why read it:* AWS  

<https://dl.acm.org/doi/epdf/10.1145/1653662.1653687>

---

## Notes on this index

- Entry 13 appears twice in the tracker: once for FRIME (Kim et al., IEEE TIFS),
  once for Ristenpart et al. The second is incomplete in the tracker — no authors
  or venue recorded, and its access field contains a stray number. It is reproduced
  here as-is rather than guessed at; fill it in from the tracker and regenerate.
- Entries marked *Not Started* have their method notes taken from the abstract or
  a secondary description, not from having read the paper. Treat those figures as
  unverified, as the tracker itself already flags for FRIME.

## Why the papers themselves are not here

The PDFs live with the thesis documents, not in this repository:

- Most are third-party publications, and redistributing them in a public repo is a
  licensing question rather than a technical one.
- `comments.png` is supervisor correspondence and is not for publication.
- The mid report is still being written and carries open TODOs.
- A papers folder in git grows history permanently; links and a tracker entry are
  enough to re-obtain any of them.

What *does* travel is the derived knowledge: which paper matters, why, and what it
contributed — which is what a fresh checkout actually needs.
