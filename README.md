# NetMedEx

**V2.7 · From Questions to Discovery**

Explore biomedical literature as a network and trace each connection back to its sources.

NetMedEx turns PubTator3 annotations into an interactive network. Pick two concepts in **Graph**, compare the routes between them in **Path Finder**, then ask **NEXIA** to check the papers behind each step. Click a recognized path in the answer to highlight it back on the graph.

[Quick start](#quick-start) · [Path Finder](#find-paths-between-two-concepts) · [Discovery](#review-a-hypothesis) · [Network topology](#explore-network-topology) · [NEXIA](#work-with-nexia) · [Architecture](#architecture) · [Command line](#command-line) · [Changelog](CHANGELOG.md)

![Path Finder with metformin and the breast cancer pathway as endpoints, a full network of 41 nodes and 154 edges, and a NEXIA example answer citing five PMIDs](docs/img/readme/linked.png)

*The full network from 100 articles contains 41 nodes and 154 co-mention edges. In the example reply, select **autophagy** under **Highlight Entity in Network** to locate it between metformin and the breast cancer pathway. Use Path Finder to compare other routes.*

## Quick start

### Run with Docker

```bash
docker run --rm -p 127.0.0.1:8050:8050 lsbnb/netmedex:latest
```

Open [NetMedEx on localhost](http://127.0.0.1:8050). This command removes the container when you stop it. Export any results you want to keep before closing it.

To build the image from your checkout, run `docker build -t netmedex:local .` in the repository root and use `netmedex:local` in the command above.

### Run from source

Use Python 3.11 or later. In a Bash shell, run the following commands.

```bash
git clone https://github.com/lsbnb/NetMedEx.git
cd NetMedEx
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
netmedex run
```

On Windows PowerShell, create the environment with `py -m venv .venv` and activate it with `.\.venv\Scripts\Activate.ps1`. The same installation and launch commands apply.

The development server defaults to [127.0.0.1:8050](http://127.0.0.1:8050). For Gunicorn on Linux or macOS, install it with `python -m pip install gunicorn` and run `HOST=127.0.0.1 bash start_webapp.sh`. The [startup script](start_webapp.sh) generates a shared session secret for its workers. Set HOST explicitly because the script otherwise defaults to all interfaces.

## Your first network

Try a keyword search without a model or API key. Live searches require internet access.

1. In **Search**, select **PubTator3 API** and **Text Search**. Enter `"metformin" AND "breast cancer"` and leave **AI Search** off.
2. Expand **Network Construction** and set **Edge Construction Method** to **Co-occurrence (Fast)**. Click **Submit**.
3. In **Graph**, select an edge and inspect the supporting PubMed identifiers (PMIDs). Open a paper to check how the authors describe the two concepts.
4. Open **Path Finder (A → B)**. Choose two nodes as **Start** and **End**, then click **Find Paths**. Add a **Via** filter to investigate a specific intermediate.
5. Export the network as **HTML** to explore in a browser or **XGMML** to continue in Cytoscape. Save **PubTator** annotations for another analysis, **RIS** for a reference manager or **.pkl** to reload the graph.

| 1. Enter the query with AI Search off | 2. Choose Co-occurrence (Fast) |
| --- | --- |
| ![PubTator3 text search for metformin and breast cancer](docs/img/readme/query.png) | ![Network Construction with all nodes, co-occurrence edges and NPMI weighting](docs/img/readme/construction.png) |

You can also start from a PMID list, upload a **PubTator File**, or restore a trusted graph on installations that allow pickle uploads. Graph uploads are disabled by default.

### Choose what an edge means

| Edge construction method | Evidence represented | Requires an LLM |
| --- | --- | --- |
| Co-occurrence (Fast) | Two concepts appear in the same article. The edge is undirected. | No |
| BioREx Relations Only | PubTator3 supplies a relation annotation for the pair. Coverage depends on the input. | No |
| Semantic Analysis (LLM) | A model extracts relationships from text. Inspect the direction, wording and source before interpreting a mechanism. | Yes |

The web form defaults to **Semantic Analysis**. The CLI defaults to **co-occurrence**. Record the method and filtering thresholds when comparing networks.

## Find paths between two concepts

Open **Graph → View & Explore → Path Finder (A → B)**. Use this example to investigate which concepts connect metformin to the breast cancer pathway. The [CLI example](#command-line) describes how the graph in the screenshots was built.

1. Set **Start A** to **metformin** (Chemical, `MESH:D008687`) and **End B** to **breast cancer** (Pathway, `map05224`). Check the type and ID when names overlap. For a broader search, enter `@pathway` as an endpoint to consider a group of pathways.
2. Leave **Via** empty, set **Max hops** to **3** and click **Find Paths**. A hop is one edge. Choose **2** for a single intermediate with **Via**, or **4–5** for wider exploration. Use the swap button to explore the reverse direction.
3. Select **All (10) Paths** to compare the returned routes in this example. Click an individual result to highlight just that route. If the search adds temporary nodes, **Pin** keeps them when you click **Clear**.
4. To require an intermediate, choose **autophagy** under **Via** and search again. Use **+** to add a second intermediate and choose **In order** or **Any order**. **Exclude generic intermediates** helps keep broad terms out of the results.

![Graph panel with metformin and the breast cancer pathway selected as endpoints, three hops allowed and ten routes arranged from left to right](docs/img/readme/comparison.png)

*Pathway Flow places the endpoints on opposite sides. The upper route passes through autophagy. The lower three-hop route passes through cell cycle and cell cycle arrest. Left-to-right placement alone carries no biological direction.*

For a three-column comparison, set **Start** to `@Chemical`, **End** to `@Disease`, **Via** to `@Gene` and **Max hops** to **2**. Click **Find Paths** to arrange matching chemicals on the left, genes in the middle and diseases on the right. Click again to restore the columns after dragging nodes. The columns indicate search order. A co-mention does not establish a causal relationship.

![Seven two-hop paths from two chemicals through three genes to two diseases](docs/img/readme/path-groups.png)

Select a **Via** to choose how **Max hops** applies. **Total hops** (default 3) limits the entire route. **Hops per segment** resets the same limit at each required Via. With 3 hops per segment, A → X → Y → Gene → Z → W → B qualifies. A route with 4 hops before Gene and 2 after it does not. Two Via filters create three segments. Clearing all Via filters restores **Total hops**. Longer routes can reach the search budget, so check the coverage report.

### Inspect the V2.6 ranking

**Question + evidence** is the default in Path Finder. Expand **How are paths ranked?** for the ordering rules, then **View evidence** below any result to check each step, its quotations and linked PMIDs. In the example below, shared papers contain co-mentions and provide no aligned forward quotations.

![V2.6 Path Finder showing the evidence behind an exploratory association](docs/img/readme/path-evidence.png)

| Evidence label | What NetMedEx found in the graph |
| --- | --- |
| Evidence-supported steps | Each step has a matching forward relation and aligned quotation. No reverse quotation, opposing regulatory signs or explicit no-effect annotation was flagged. |
| Potential mechanism | At least one step has a forward quotation. Other steps lack one, or a warning needs review. |
| Exploratory association | No step has a matching forward quotation. The link may be undirected, unquoted or supported only in reverse. |

The ranking compares these tiers first, then counts distinct terms from the recorded question in intermediate names and aliases, followed by additional matches in article titles. It excludes endpoint terms. Matching uses words already present in the graph and may miss synonyms or translations. Next come the fraction of steps with aligned forward quotes, absence of warnings, and whether one PMID provides forward quotes for every step of a multi-step route. Remaining ties use the Balanced score. Search limits still apply before ranking. **Balanced**, **High Impact** and **Recent** remain available.

Use the labels to prioritize reading. A shared PMID or a fully quoted route alone cannot confirm the entire mechanism. Check the original text, experimental conditions and direction of each relation.

### Read a path one step at a time

![Path Finder highlighting the two co-mentions linking metformin and the breast cancer pathway through autophagy](docs/img/readme/path.png)

*The selected path reads “0/2 quoted”. Both steps are co-mentions. Neither has a quotation supporting a directional mechanism. Here the breast cancer node is a pathway (map05224), so check the entity type and identifier when selecting endpoints.*

For a path `A → B → C`, check the sources for both steps. The papers may describe different species, tissues or experiments.

- **Follow arrows** prevents traversing a known arrow backwards. Undirected edges remain eligible.
- **2/3 quoted** means two of three steps have a matching forward mechanism event with an aligned quotation.
- **Same paper** means at least one PMID supports every step with directional quotations. Even so, the paper may never have tested the complete chain.
- **Coverage** shows how many candidates the search explored, retained and displayed. Check for truncation before interpreting an empty result.

## Review a hypothesis

Open **NEXIA → Discovery** or use **Graph → View & Explore → Path Finder → Discover hypotheses**. Both open the same review panel alongside the network. Start with a highlighted path or leave the graph unselected. With one recognized topic, Discovery explores two steps outward. With multiple concepts it looks for bridges between them. Automatic recommendations show up to five distinct intermediates. Highlighted paths retain their separate ten-route limit. If there are no candidates, use **Find Paths** to select a route.

Ranking checks for conflicting evidence, species mismatches, review-only support, directional quotes and question matches. Unquoted pairs retain the bridge cost based on article support and node degree. Further signals include separate papers and the absence of a direct edge. The review card and offline report show evidence gaps and a prediction to assess. Discovery uses the session graph, including nodes outside the current view. [Validation and limitations (繁體中文)](docs/discovery_validation_zh.md).

![V2.7 Discovery panel showing a candidate question, two evidence gaps and separate PubMed checks](docs/img/readme/discovery.png)

1. Select a route. The proposed question follows the node order. Expand each paper count to inspect PMIDs and directional quotes. **Review first** prioritizes a step without a forward quote, then warnings and limited support. Reverse evidence, opposing effects and reported null results are separate flags.
2. Preview the two queries. **Check PubMed** sends the displayed terms to NCBI. The novelty check looks for all path terms in titles or abstracts. The second query looks for null or opposing language around the priority step. Each search screens up to 100 results, excludes session PMIDs locally and retrieves titles and abstracts for up to five additional papers. Expand a title to check literal sentence matches. PubMed records outside the session may still describe the same study.
3. Click a step to focus its nodes and click it again to see the route. **Ask NEXIA** submits a question about just this path. Suggested questions fill the composer for editing. Discovery uses papers on consecutive edges within the applied scope and leaves prior conversation out of the model prompt. After a Discovery reply, choose **Show Discovery controls** to reopen the path and evidence checks.
4. **Research timeline** keeps review notes separate from chat memory. **Report** downloads the combined offline HTML, including network history, chat and Discovery checks. External search results remain separate from model evidence. Switch to **Answer** or **Explore** to leave the preview and restore the previous highlights.

A match can concern a different model, intervention or outcome. Missing results can reflect synonyms, indexing gaps or search limits. Neither a match nor an empty search establishes novelty, causality or contradiction.

## Explore network topology

![Question focus with metformin and the breast cancer pathway outlined in orange and five exploratory bridges collapsed below Find Paths](docs/img/readme/overview.png)

**Question focus** opens with the question entities and their local context. Below **Find Paths**, expand **Exploratory bridges** to inspect candidate two-hop routes. Expanding the list leaves the graph unchanged. Select a route to add it in violet. Use **Undo** on the canvas to remove the latest addition.

The list shows up to **5** candidates per pair for two question entities, **3** for three or four, and **2** for five or more. It uses the same evidence and question criteria, then breaks ties by article support and a penalty for highly connected nodes. For automatically paired entities it compares both directions before displaying the better-supported orientation. To search the full graph for a different pair, select an edge and use **Find Bridges**.

For example, **5 / 5 PMIDs · 5 shared** means five articles are associated with each step and the same five occur on both edges. Shared PMIDs alone cannot establish direction or causality.

| Graph → View & Explore → View & Arrange | Graph → Display & Expand → Advanced |
| --- | --- |
| ![Layout selector, Isolate focus, Arrange, Spread and Reset Graph View](docs/img/readme/arrange.png) | ![Show Communities and the fCose Node Repulsion slider set to 90000](docs/img/readme/advanced.png) |

| Goal | Controls and effect |
| --- | --- |
| Compare routes | Select **Pathway Flow** for left-to-right paths or **Hierarchical Flow** for a top-down view. **Arrange** moves highlighted nodes, or the whole view if nothing is highlighted. Click it again to restore their positions. |
| Separate crowded labels | Choose **fCose** and increase **Node Repulsion** under **Display & Expand → Advanced**. **Spread** recalculates spacing. The circular arrow resets the graph view and zoom. |
| Examine clusters | Turn on **Show Communities** under **Advanced**. Try **Circle** or **Concentric** to inspect the same connections from a different layout. Changing layout preserves the graph's edges. |
| Inspect the connected core | In **Filter**, choose relationship and node types. Open **Strength, Degree & Timeline** to adjust edge strength and **Minimal Degree**. Degree depends on the current view. Set it back to 1 to restore nodes hidden by that threshold. |
| Focus or expand | **Isolate focus** hides surrounding context. To bring in a specific entity, use **Display & Expand → Connect to Core Nodes**, choose a hop limit and click **Add & connect**. |

## Work with NEXIA

### The animated companion

NEXIA greets you on the search screen, follows the mouse and changes poses as NetMedEx retrieves articles, builds a graph, searches paths and prepares replies. The animation runs locally in the browser. It requires no model connection or ChatGPT Pets installation.

![NEXIA riding a moving wave while the chat prepares a reply](docs/img/readme/nexia-surf.gif)

NEXIA surfs during literature search and while preparing a reply. Click or tap the wave to jump. You can also focus the wave with the keyboard and press **Space**. Click NEXIA on the welcome screen or in the chat header for a surprise jump. Try again for a different hop or a midair wave. While surfing, NEXIA performs a random trick on the board. Neither action submits a question or changes the network.

Choose **NEXIA → ⋯ → Pause animation** to keep the robot still. Choose **Resume animation** to turn motion back on. This preference stays in your browser. When your system requests reduced motion, NEXIA stays still automatically.

### From the graph to a question

Click the **NEXIA** robot above the graph legend to open or restore the assistant. On smaller screens, look near the upper-right edge of the graph. [Connect a model](#connect-a-model) before sending your first question. Keep the panel docked to see the selected path alongside your conversation.

Choose **Answer**, **Explore** or **Discovery** above the input box. Switching modes affects the next question. Each numbered question and its reply stay together with the mode, literature scope and citation count recorded for that turn. Click the question to collapse or reopen it.

For long answers, click the expand icon in the NEXIA header to enter **Reading mode**. Use **Jump to question** to reopen a previous answer. Click the same icon to return to the graph.

Use **Refine question** to bring a candidate path back to Answer as an editable question. An existing draft takes priority.

NEXIA follows the language of each question. For automatic view analysis and Discovery prompts, it uses the original research question. Quoted evidence and biomedical names can remain in the source language.

**Answer** is the default for each session. NEXIA uses the current question, conversation history and applied literature scope. It prioritizes the original research question over the optimized search query when setting the topic. Highlighting a path adds no extra evidence to a focused question. A study or entity on that path can still come up independently through retrieval.

![Explore selected in NEXIA with the autophagy bridge highlighted in violet and five shared PMIDs shown in the sidebar](docs/img/readme/exploratory.png)

| What you want to do | What to select |
| --- | --- |
| Check a particular path | Select a path and choose **Explore** above the input box. Check the green path count, then ask about “this path” or name a node on it. Switch back to **Answer** to leave the current view out of subsequent questions. |
| Summarize the visible network once | Click **Synthesize Answer from View** or **Analyze this network**. In Answer or Explore this uses the current view for one request. Discovery keeps the selected path as its scope. |
| Restrict the papers searched | Shift-drag over nodes and apply the selection under **Scope**. Clicking a node or changing the layout alone leaves the applied literature scope unchanged. Return to **Full Network** to broaden retrieval. |

For the autophagy route, try this question.

> Which papers cover both steps of the highlighted path? Do they establish direction?

![Expanded NEXIA example answer with five shared PMIDs, a table comparing the two steps and buttons to highlight the three entities in Graph](docs/img/readme/nexia-answer.png)

*This example answer was written for the guide using the sample graph and displayed in NEXIA. The sidebar excerpt below shows the same exchange. Live model replies vary.*

**How to check the answer.** The graph records five PMIDs on both edges, including [PMID 34644456](https://pubmed.ncbi.nlm.nih.gov/34644456/). Both edges are symmetric co-mentions without a stored directional quotation. That explains the **0/2 quoted** label. Open a PMID to review the paper, then select **autophagy** under **Highlight Entity in Network** to locate the intermediate on the graph.

### From an answer back to the graph

1. **Locate the claim.** Click a recognized path in a NEXIA reply. NetMedEx matches the names against the session graph and highlights the route. Matching nodes outside the current view can appear on the canvas. Use **Undo** to remove those additions.
2. **Inspect the links.** Select each edge and compare the PMIDs with the answer. If the graph connects two named concepts through an intermediate, check each intervening edge before interpreting the claim as a direct relationship.
3. **Search for missing evidence.** When available, choose **Supplement Weakest Link**. Review the proposed search and submit it to create a new graph version. NetMedEx merges nodes by ID and papers by PMID.
4. **Compare versions.** The supplement panel compares the original question with this round’s question. Matching words help explain the search focus but do not establish a mechanism. When the graph changes, use **Show only changed nodes and edges** to isolate the differences. Open **Research timeline** to inspect new PMIDs and conflicting relationships. Reprocessing an existing article adds no independent source.

### Connect a model

Open the gear under **NEXIA** and choose **AI Connection**. Select OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, NVIDIA NIM or a local OpenAI-compatible endpoint. Choose a model and click **Test & Connect**. This sends a short generation request and may incur charges. Retest after changing the configuration.

For server configuration, see [`.env.example`](.env.example). Keep credentials out of version control. **Save as server default** writes the verified settings, including the key, to the server's `.env`. Leave `NETMEDEX_ALLOW_WEB_ENV_WRITE` disabled on shared deployments. The loopback check does not authenticate administrators.

| Connect a model | NEXIA sidebar with the question and reply excerpt |
| --- | --- |
| ![AI Connection showing provider choices, model selection and Test & Connect](docs/img/readme/connection.png) | ![NEXIA showing the question, five shared PMIDs and an excerpt of the example answer](docs/img/readme/nexia.png) |

### Resume or share a session

**Search History → View** restores a saved conversation and scope. **Rerun** starts a fresh conversation. A supplement inherits the parent conversation at integration time.

Use **Save** in NEXIA to download an offline HTML report with the conversation, graph views and timeline. PubMed links still require internet access.

> [!IMPORTANT]
> Reports can include inherited messages and graph data outside the visible selection. Review the file before sharing. When using a remote model, consider which questions and literature excerpts will be sent to the provider.

## Architecture

With **AI Search** enabled, start with a question such as “How is metformin related to breast cancer?” The language model identifies the main concepts, translates them into English when needed and builds a PubTator3 Boolean query. One possible query is `"metformin" AND "breast cancer"`.

![A user question becomes a PubTator3 Boolean query through AI Search. Annotated articles form a network. Text RAG and Graph RAG supply evidence to NEXIA, where the user can revisit a path or submit a follow-up search.](docs/img/readme/architecture.svg)

**How NEXIA combines evidence.** Text RAG finds relevant passages in abstracts. Graph RAG follows entities and relationships, including paths selected in Path Finder. Within the applied literature scope, NEXIA combines these sources to answer the question. The return arrows lead to **02 Graph** for checking a path and **01 Search** for a user-approved supplement.

**Other entry points.** The Dash app and CLI share the same graph builder. With AI Search off, you can submit English keywords or PMIDs directly to PubTator3. A PubTator file enters at network construction. A saved graph opens at graph exploration. From there you can export the network or save the graph views and conversation in an offline report.

| Component | Responsibility | Source |
| --- | --- | --- |
| Search and ingestion | Fetch annotations, parse files and coordinate web searches | [AI query translation](webapp/llm.py), [PubTator client](netmedex/pubtator.py), [parser](netmedex/pubtator_parser.py), [pipeline](webapp/callbacks/pipeline.py) |
| Network construction | Build the graph, normalize concepts and retain evidence for each edge | [Graph builder](netmedex/graph.py), [normalization](netmedex/normalization.py), [edge evidence](netmedex/edge_evidence.py) |
| Graph exploration | Render the Cytoscape.js canvas, rank paths and expose supporting passages | [Graph UI](webapp/components/graph.py), [path search](webapp/callbacks/path_search.py), [path discovery](netmedex/path_discovery.py) |
| NEXIA | Restrict evidence by scope, retrieve graph context and search abstracts using ChromaDB | [Scope](webapp/chat_scope.py), [graph retrieval](netmedex/graph_rag.py), [abstract retrieval](netmedex/rag.py), [chat callbacks](webapp/callbacks/chat_callbacks.py), [path highlighting](webapp/callbacks/chat_path_show.py) |
| Discovery | Generate path-based questions, compare step evidence, screen outside papers and export a report | [Review and screening](netmedex/discovery.py), [Discovery panel](webapp/components/discovery.py), [callbacks](webapp/callbacks/discovery.py) |
| Research history | Restore sessions, merge supplemental evidence and export reports | [History](webapp/search_history.py), [supplements](webapp/supplement.py), [graph merge](netmedex/graph_merge.py), [reports](webapp/research_report.py) |

## Command line

After [installing from source](#run-from-source), fetch one article by PMID and build a network from its annotations.

```bash
netmedex search -p 22429397 -o sample.pubtator
netmedex network -i sample.pubtator -w 1 -o sample.html
```

Open `sample.html` in a browser. Every pair shares the same article. This illustrates why a dense co-occurrence network can come from very little independent evidence. The default edge weight cutoff of 2 would remove every edge in this example.

For a larger search, save the annotations once and reuse them for both outputs.

```bash
netmedex search -q '"metformin" AND "breast cancer"' --sort score --max_articles 100 -o articles.pubtator
netmedex network -i articles.pubtator -w 2 --community -o network.html
netmedex network -i articles.pubtator -w 2 -f pickle -o network.pickle
```

The Graph and Path Finder screenshots use 100 articles, frequency weighting and a minimum edge weight of 4. The web form above shows NPMI as a separate weighting option. To open the example graph at startup, run these commands from the repository root in Bash. Live search results can change.

```bash
netmedex network -i articles.pubtator --weighting_method freq -w 4 -f pickle -o demo.pkl
NETMEDEX_PRELOAD_GRAPH="$PWD/demo.pkl" netmedex run
```

For optional chat, set `OPENAI_API_KEY` in your environment and run the following command. The graph must be written with `-f pickle`. The filename extension alone does not select the format.

```bash
netmedex chat -g network.pickle --llm_provider openai \
  -q "Which connections have support from multiple papers? List the PMIDs."
```

Use `netmedex search --help`, `netmedex network --help` and `netmedex chat --help` for provider, filtering and extraction options.

## Integrations and development

- **Python** — Use the [chat bridge example](examples/netmedex_chat_bridge.py) to embed a graph-backed conversation in another application.
- **HTTP** — Install `python -m pip install -e ".[api]"` and run `python -m uvicorn netmedex.fastapi_bridge:app --host 127.0.0.1 --port 8000`. See the [client example](examples/netmedex_fastapi_client.py). Set `NETMEDEX_API_KEY` before exposing session routes to other hosts.
- **Contributions** — Install `python -m pip install -e ".[dev]"` for development tools. Include a small reproducible example when reporting a graph or evidence issue.

## Authors and license

[Zheng-Xiang Ye](https://github.com/yehzx), [Chung-Yen Lin](https://github.com/cylin2022) and [Shu-Hwa Chen](https://github.com/HMSophia) · [LSBNB](https://github.com/lsbnb), Institute of Information Science, Academia Sinica, Taiwan

Released under the [MIT License](LICENSE).
