# NetMedEx

**Explore biomedical literature as a network and trace each connection back to its sources.**

NetMedEx turns PubTator3 annotations into an interactive graph of genes, diseases, chemicals and other biomedical concepts. Use **Path Finder** to compare routes between concepts, inspect the papers behind each step, and ask **NEXIA** to identify gaps in the evidence. A follow-up search can extend the graph while preserving the earlier version.

[What's new in v2.4.9](CHANGELOG.md) · [Quick start](#quick-start) · [Architecture](#architecture) · [Command line](#command-line) · [Integration examples](examples)

![NetMedEx v2.4.9 showing a focused network around metformin and breast cancer with Path Finder open](docs/img/readme/overview.png)

*Question focus shows 15 of 41 nodes in this example. Switch to Full network to see the remaining nodes.*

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

### Read a path one step at a time

![Path Finder highlighting the two co-mentions linking metformin and the breast cancer pathway through autophagy](docs/img/readme/path.png)

*The selected path reads “0/2 quoted”. Both steps are co-mentions. Neither has a quotation supporting a directional mechanism. Here the breast cancer node is a pathway (map05224), so check the entity type and identifier when selecting endpoints.*

For a path `A → B → C`, check the sources for both steps. The papers may describe different species, tissues or experiments.

- **Follow arrows** prevents traversing a known arrow backwards. Undirected edges remain eligible.
- **2/3 quoted** means two of three steps have a matching forward mechanism event with an aligned quotation.
- **Same paper** means at least one PMID supports every step with directional quotations. Even so, the paper may never have tested the complete chain.
- **Coverage** shows how many candidates the search explored, retained and displayed. Check for truncation before interpreting an empty result.

## Architecture

The Dash application and CLI share the Python graph builder. The web application adds interactive views, saved searches and conversation history. NEXIA combines graph traversal with retrieval over the selected literature.

```mermaid
flowchart TD
    A["Keywords or PMIDs"] --> B["PubTator3 API"]
    B --> C["Parse annotated articles"]
    D["PubTator file"] --> C
    C --> E["Build and weight edges"]
    E --> F["NetworkX graph with PMID evidence"]
    G["Saved graph"] --> F
    F --> H["Graph and Path Finder"]
    F --> I["Applied evidence scope"]
    I --> J["Graph and abstract retrieval"]
    H -->|Current view and paths| K["NEXIA"]
    J --> K
    K -->|User submits a supplement| A
    F --> L["Network exports"]
    H --> M["Offline research report"]
    K --> M
```

| Component | Responsibility | Source |
| --- | --- | --- |
| Search and ingestion | Fetch annotations, parse files and coordinate web searches | [PubTator client](netmedex/pubtator.py), [parser](netmedex/pubtator_parser.py), [pipeline](webapp/callbacks/pipeline.py) |
| Network construction | Build the graph, normalize concepts and retain evidence for each edge | [Graph builder](netmedex/graph.py), [normalization](netmedex/normalization.py), [edge evidence](netmedex/edge_evidence.py) |
| Graph exploration | Render the Cytoscape.js canvas, rank paths and expose supporting passages | [Graph UI](webapp/components/graph.py), [path search](webapp/callbacks/path_search.py), [path discovery](netmedex/path_discovery.py) |
| NEXIA | Restrict evidence by scope, retrieve graph context and search abstracts using ChromaDB | [Scope](webapp/chat_scope.py), [graph retrieval](netmedex/graph_rag.py), [abstract retrieval](netmedex/rag.py), [chat callbacks](webapp/callbacks/chat_callbacks.py) |
| Research history | Restore sessions, merge supplemental evidence and export reports | [History](webapp/search_history.py), [supplements](webapp/supplement.py), [graph merge](netmedex/graph_merge.py), [reports](webapp/research_report.py) |

## Work with NEXIA

### Connect a model

Open the gear under **NEXIA** and choose **AI Connection**. Select OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, NVIDIA NIM or a local OpenAI-compatible endpoint. Choose a model and click **Test & Connect**. This sends a short generation request and may incur charges. Retest after changing the configuration.

For server configuration, see [`.env.example`](.env.example). Keep credentials out of version control. **Save as server default** writes the verified settings, including the key, to the server's `.env`. Leave `NETMEDEX_ALLOW_WEB_ENV_WRITE` disabled on shared deployments. The loopback check does not authenticate administrators.

| Connect a model | Prepare a question about the highlighted path |
| --- | --- |
| ![AI Connection showing provider choices, model selection and Test & Connect](docs/img/readme/connection.png) | ![NEXIA with full network scope and a draft question asking for quotations and PMIDs for the highlighted path](docs/img/readme/nexia.png) |

### Investigate a weak link

1. **Set the evidence scope.** Apply a selection under **Scope** to restrict the literature NEXIA can retrieve. Clicking a node alone leaves the scope unchanged.
2. **Include the path.** Enable **Use current view** to add visible nodes and highlighted paths to the question. This control leaves the literature scope unchanged.
3. **Ask for a source check.** Try “For each step in the highlighted path, list the PMID, quote the supporting sentence, and flag any step supported only by co-mention.”
4. **Expand the evidence.** Choose **Supplement Weakest Link**, edit the proposed search and submit it. NetMedEx merges nodes by identifier and papers by PMID into a new graph version. Reprocessing a paper adds no independent source.
5. **Review the changes.** Use **Changes only** and **Research timeline** to inspect added PMIDs and potentially conflicting relationships. Check the underlying passages before drawing conclusions.

### Resume or share a session

**Search History → View** restores a saved conversation and scope. **Rerun** starts a fresh conversation. A supplement inherits the parent conversation at integration time.

Use **Save** in NEXIA to download an offline HTML report with the conversation, graph views and timeline. PubMed links still require internet access.

> [!IMPORTANT]
> Reports can include inherited messages and graph data outside the visible selection. Review the file before sharing. When using a remote model, consider which questions and literature excerpts will be sent to the provider.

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
