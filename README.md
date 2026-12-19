# NetMedEx

**Explore biomedical literature as a network and trace each connection back to its sources.**

NetMedEx turns PubTator3 annotations into an interactive network. Pick two concepts in **Graph**, compare the routes between them in **Path Finder**, then ask **NEXIA** to check the papers behind each step. Click a recognized path in the answer to highlight it back on the graph.

[Quick start](#quick-start) · [Path Finder](#find-paths-between-two-concepts) · [Network topology](#explore-network-topology) · [NEXIA](#work-with-nexia) · [Architecture](#architecture) · [Command line](#command-line) · [Changelog](CHANGELOG.md)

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
2. Leave **Via** empty, set **Max hops** to **3** and click **Find Paths**. A hop is one edge. The selector also offers 4 and 5 hops. Use the swap button to explore the reverse direction.
3. Select **All (10) Paths** to compare the returned routes in this example. Click an individual result to highlight just that route. If the search adds temporary nodes, **Pin** keeps them when you click **Clear**.
4. To require an intermediate, choose **autophagy** under **Via** and search again. Use **+** to add a second intermediate and choose **In order** or **Any order**. **Exclude generic intermediates** helps keep broad terms out of the results.

![Graph panel with metformin and the breast cancer pathway selected as endpoints, three hops allowed and ten routes arranged from left to right](docs/img/readme/comparison.png)

*Pathway Flow places the endpoints on opposite sides. The upper route passes through autophagy. The lower three-hop route passes through cell cycle and cell cycle arrest. Left-to-right placement alone carries no biological direction.*

### Read a path one step at a time

![Path Finder highlighting the two co-mentions linking metformin and the breast cancer pathway through autophagy](docs/img/readme/path.png)

*The selected path reads “0/2 quoted”. Both steps are co-mentions. Neither has a quotation supporting a directional mechanism. Here the breast cancer node is a pathway (map05224), so check the entity type and identifier when selecting endpoints.*

For a path `A → B → C`, check the sources for both steps. The papers may describe different species, tissues or experiments.

- **Follow arrows** prevents traversing a known arrow backwards. Undirected edges remain eligible.
- **2/3 quoted** means two of three steps have a matching forward mechanism event with an aligned quotation.
- **Same paper** means at least one PMID supports every step with directional quotations. Even so, the paper may never have tested the complete chain.
- **Coverage** shows how many candidates the search explored, retained and displayed. Check for truncation before interpreting an empty result.

## Explore network topology

![Question focus in the Graph panel with the two query concepts outlined and their neighboring nodes arranged around them](docs/img/readme/overview.png)

*Question focus initially shows 15 of 41 nodes. Path Finder brings two more into view in the example above. Switch to Full network to see every node that passes the current filters.*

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

### From the graph to a question

Open **NEXIA** on the right edge of the graph. [Connect a model](#connect-a-model) before sending your first question. Keep the panel docked to see the selected path alongside your conversation.

| What you want to do | What to select |
| --- | --- |
| Check a particular path | Click a Path Finder result, turn on **Use current view** and check the green path count above the input. Ask about “this path” or name a node on it. Click **×** on the notice to skip the highlighted paths for the next message. |
| Summarize the visible network | Click **Synthesize Answer from View** above the graph. To compare a smaller set of routes, highlight them first. |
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
4. **Compare versions.** Use **Changes only** to locate affected edges and **Research timeline** to inspect new PMIDs and conflicting relationships. Reprocessing an existing article adds no independent source.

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
