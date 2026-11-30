# NetMedEx: A Containerized Platform for Multi-Scale Biomedical Knowledge Discovery and Epistemically Grounded Graph-RAG Mechanism Interrogation

**Authors:** Zheng-Xiang Ye$^1$, Shu-Hwa Chen$^2$, Chung-Yen Lin$^{3,*}$  
$^1$Department of Computer Science and Information Engineering, National Taiwan University, Taipei, Taiwan  
$^2$Department of Biomedical Informatics, Taipei Medical University, Taipei, Taiwan  
$^3$Institute of Information Science, Academia Sinica, Taipei, Taiwan  
$^*$**Corresponding Author:** Chung-Yen Lin ([cylin@iis.sinica.edu.tw](mailto:cylin@iis.sinica.edu.tw))  
**Category:** Stand-alone application (Containerized / Docker)  
**Project Links:** GitHub: [https://github.com/lsbnb/NetMedEx](https://github.com/lsbnb/NetMedEx) | Docker Hub: [https://hub.docker.com/r/lsbnb/netmedex](https://hub.docker.com/r/lsbnb/netmedex) | Online Documentation: [https://yehzx.github.io/NetMedEx/](https://yehzx.github.io/NetMedEx/)

---

### 1. Overview & Scope
Extracting mechanistic pathways and regulatory relationships across vast biomedical literatures remains a major bottleneck in nucleic acid, functional genomics, and translational research. **NetMedEx** is an end-to-end, containerized standalone application that integrates over **30 million PubMed/PubTator3 records** into dynamic, entity-normalized knowledge graphs and interrogates them via an epistemically grounded **Hybrid Graph-RAG AI agent**. NetMedEx is inherently **species- and disease-agnostic**, supporting functional genomics across humans, standard model organisms (e.g., *M. musculus*, *D. rerio*, *D. melanogaster*, *C. elegans*), and non-model systems. It seamlessly spans non-coding RNAs (miRNA, circRNA, lncRNA), regulatory genes, epigenetic modifications, small-molecule therapeutics, and clinical phenotypes without being restricted to any single narrow pathology.

### 2. Input, Methods, and Output
* **Input Data (Zero External Pre-processing):** Users directly supply standard raw biomedical identifiers or free text—including multi-gene lists, disease/chemical keywords, standard CSV/TSV matrices, or PubMed PMIDs. NetMedEx natively supports **multilingual natural-language queries** (e.g., English, Traditional/Simplified Chinese, Japanese), automatically parsing, translating, and mapping user input into standardized MeSH/NCBI ontology syntax without third-party converters.
* **Core Methods (End-to-End Analytics):** 
  1. *Entity Extraction & Normalization:* Integrates PubTator3 APIs with specialized recognition modules for regulatory RNAs and subcellular organelles, unified by **SapBERT + MeSH CUI** cross-alias deduplication.
  2. *Topological Graph Modeling:* Constructs weighted networks integrating Normalized Pointwise Mutual Information (NPMI), calibrated edge extraction confidence, and query relevance. Implements Louvain community clustering and Dijkstra weighted shortest-path discovery.
  3. *5-Layer Hybrid Graph-RAG Reasoning:* Employs Reciprocal Rank Fusion (BM25 + ChromaDB dense retrieval) combined with dynamic 2-hop topological traversals to extract cross-document bridging mechanisms.
* **Output & Visualization:** Generates responsive, standalone Cytoscape-powered HTML reports, standard XGMML networks, BioC-JSON annotations, and RIS citations. Outputs include an interactive 5-layer synthesis with bi-directional network highlighting: clicking any statement instantly focuses and reveals the corresponding evidence paths and PubMed abstract cards on the canvas.

### 3. Novelty & Advantages over Existing Software
* **Pain Points of Existing Tools:** 
  - *BioKDE* relies on pre-indexed, static relational tables with substantial querying latency, lacking dynamic multi-hop traversal and conversational AI-driven hypothesis interrogation.
  - *Semantic Scholar* and traditional PubMed search engines operate predominantly on flat document-level vector/keyword matching, failing to reconstruct multi-paper topological pathways ($A \to C \to B$) where intermediate regulators are never co-mentioned in a single abstract.
  - *Generic RAG & LLMs* either succumb to hallucinations when inferring multi-hop chains or retreat into trivial, conservative summarization of 1-hop common facts already known to the user.
* **Methodological Breakthrough:** 
  > *By decomposing multi-hop reasoning paths into individually verifiable, evidence-linked assertions at the graph layer and structuring responses according to their epistemic status at the language generation layer, NetMedEx integrates rigorous evidence grounding with exploratory hypothesis generation, enabling biomedical researchers to distinguish established findings from hypothesis-generating cross-document inferences.*
* **Epistemic Integrity & Usability:** Unlike black-box chatbots, NetMedEx strictly stratifies outputs into *Layer 1 (Direct Evidence with model organism context)*, *Layer 2 (Correlational Inferences)*, *Layer 3 (Causal Multi-Hop Hypotheses)*, *Layer 4 (Executive Summary)*, and *Layer 5 (Actionable Validation Questions)*. All claims are edge-grounded (`[PMID]`, `[Human]`, `[In Vitro]`).
* **Containerized Portability:** NetMedEx requires zero environment setup, avoiding complex CUDA/Python dependency conflicts. It operates locally or on institutional workstations across Linux, macOS, and Windows with complete reproducibility.

### 4. Availability, Testing & License
* **Availability:** NetMedEx is fully containerized and freely accessible without registration or API lock-in:  
  `docker run -d -p 8050:8050 --name netmedex lsbnb/netmedex:latest`
* **Verification & Testing:** The container includes pre-loaded test corpora and an automated self-test suite (`docker exec netmedex pytest /app/tests`), running end-to-end network construction and RAG synthesis in under two minutes.
* **Documentation & License:** Complete English user manuals, interpretation walkthroughs, and tutorial videos are hosted online. Distributed open-source under the **MIT License**, free for all academic and non-commercial research.
