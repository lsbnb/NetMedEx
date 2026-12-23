# NetMedEx 2.7.0

NetMedEx turns PubTator3 annotations into an interactive biomedical network. Use **Path Finder** to connect two concepts, **NEXIA** to ask about the papers behind a path, and **Discovery** to check where evidence is missing.

[User guide](https://github.com/lsbnb/NetMedEx#readme) · [Architecture](https://github.com/lsbnb/NetMedEx#architecture) · [Release notes](https://github.com/lsbnb/NetMedEx/blob/main/CHANGELOG.md)

## Quick start with Docker Desktop

[Docker Desktop](https://www.docker.com/products/docker-desktop/) runs on Windows, macOS and Linux. It is the fastest way to start NetMedEx and needs no command line.

1. Install and open Docker Desktop.
2. Type `lsbnb/netmedex` in the search bar at the top, then click **Pull**.
3. Open **Images**, find `lsbnb/netmedex:latest` and click **Run** (▶).
4. Expand **Optional settings**. Set **Host port** to `8050`. You can also name the container `NetMedEx`.
5. Click **Run**. When the log shows that Gunicorn is listening, click **8050:8050** under **Containers**, or open [http://localhost:8050](http://localhost:8050).

![Setting Host port 8050 in Docker Desktop's Optional settings](https://raw.githubusercontent.com/lsbnb/NetMedEx/main/docs/img/readme/docker-desktop.png)

To stop NetMedEx, click **Stop** (■) under **Containers**. Click **Start** to run it again. To update, pull `lsbnb/netmedex:latest` again, then delete the old container and run a new one. Export your results first.

The image is built for x86-64 (amd64). On Apple silicon Macs, Docker Desktop runs it through emulation, so startup and search can be slower. A port set in Docker Desktop may accept connections from other computers on your network. To limit access to your own computer, use the command below.

## Run from the command line

The image includes the web app, graph builder and local vector search. You can search PubTator3 and explore paths without a language model. Live literature searches require internet access.

```bash
docker pull lsbnb/netmedex:latest
docker run --rm -p 127.0.0.1:8050:8050 lsbnb/netmedex:latest
```

Open [NetMedEx](http://127.0.0.1:8050). If port 8050 is busy, use `-p 127.0.0.1:8080:8050` and open [port 8080](http://127.0.0.1:8080). Export your results before stopping the container with Ctrl+C. Docker removes the container on exit.

## Build your first network without an API key

1. In **Search**, choose **PubTator3 API → Text Search**. Leave **AI Search** off and enter `"metformin" AND "breast cancer"`.
2. Under **Network Construction**, change **Edge Construction Method** from **Semantic Analysis (LLM)** to **Co-occurrence (Fast)**. Click **Submit**.
3. In **Graph**, click an edge to see the supporting PubMed IDs (PMIDs). Open a paper to check how the authors describe the two concepts.
4. Open **View & Explore → Path Finder (A → B)**. Choose two nodes, set **Max hops** to **3** and click **Find Paths**. Select a route to highlight it. Use **Via** to require a specific intermediate.

![Path Finder and NEXIA alongside a network built from 100 articles about metformin and breast cancer](https://raw.githubusercontent.com/lsbnb/NetMedEx/main/docs/img/readme/linked.png)

*In this example, the endpoint named “breast cancer” is a pathway (map05224). Check the entity type and identifier when several nodes share a name.*

## How NetMedEx connects papers, paths and questions

**Search and network construction.** Start with keywords, a PMID list or an uploaded PubTator file. Optional **AI Search** turns a question into an English Boolean query for PubTator3. The web app and CLI share a graph builder that normalizes entities and retains the papers behind each edge.

| Edge method             | What the edge represents                                         | Model required |
| ----------------------- | ---------------------------------------------------------------- | -------------- |
| Co-occurrence (Fast)    | Two concepts appear in the same article. The link is undirected. | No             |
| BioREx Relations Only   | The input contains a PubTator3 relation annotation for the pair. | No             |
| Semantic Analysis (LLM) | A language model extracts a relationship from the text.          | Yes            |

### Compare paths in Path Finder

The default **Question + evidence** ranking considers both the question and the support for each step. With a required **Via** node, choose **Total hops** to limit the whole route or **Hops per segment** to apply the limit separately before and after that node.

For A → B → C, inspect the PMIDs and quotations for each step. A label of **1/2 quoted** means only one step has a quotation supporting the indicated direction. The two steps may come from different studies. Co-occurrence alone establishes no direction or causality.

### Choose a NEXIA mode

Click the robot above the graph legend to open NEXIA. It combines graph relationships with abstract passages retrieved through BM25 keyword matching and ChromaDB vector search. Choose a mode above the input box for your next question. Each numbered question stays with its answer. Click the question to fold it, or expand NEXIA for **Reading mode** and use **Jump to question** to revisit an answer.

| Mode                | When to use it                                                                                 | Evidence used                                                                                                             |
| ------------------- | ---------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| **Answer**    | Ask a general question about the literature.                                                   | The question, conversation history and applied literature scope. Highlighting a path alone does not add it to the prompt. |
| **Explore**   | Select a path, check the green path count and ask “Which steps have a supporting quotation?” | Adds context from the current graph view, including selected paths.                                                       |
| **Discovery** | Review a candidate route and choose **Ask NEXIA**.                                       | Uses papers on consecutive edges of that route within the applied scope. Prior chat is left out of the prompt.            |

To narrow the literature search, Shift-drag over nodes and apply the selection under **Scope**. Choose **Full Network** to broaden it again. Click a recognized path in a reply to highlight it in **Graph**.

### Check a hypothesis against PubMed

1. Choose **Discover hypotheses** in Path Finder or open **NEXIA → Discovery**. Select a highlighted route or look for connections between concepts in your original question.
2. Inspect the step marked **Review first**. Check for missing quotations, reverse relationships, opposing effects or reported null results.
3. Preview both queries before choosing **Check PubMed**. One searches for papers mentioning all path terms. The other looks for null or opposing findings around the priority step. NetMedEx excludes session PMIDs and keeps external results separate from the graph and chat evidence. An empty search cannot establish novelty.

**Follow-up searches.** When **Supplement Weakest Link** is available, review and submit the proposed search to create a new graph version. Compare the original and follow-up questions in the supplement panel. Use **Research timeline** to inspect new papers and filter the graph to changed nodes and edges when available.

## Connect a language model

For AI Search, semantic extraction or NEXIA chat, click the gear in **NEXIA** to open **AI Connection**. Choose OpenAI, Anthropic, Google Gemini, OpenRouter, Groq, NVIDIA NIM or a local OpenAI-compatible endpoint. Select a model and click **Test & Connect**. This sends a short request and may incur charges.

For server configuration, use a private environment file based on the [configuration example](https://github.com/lsbnb/NetMedEx/blob/main/.env.example). For OpenAI, set `LLM_PROVIDER=openai` and `OPENAI_API_KEY` in `.env`, then run this command from the same directory.

```bash
docker run --rm -p 127.0.0.1:8050:8050 --env-file .env lsbnb/netmedex:latest
```

Keep credentials out of version control. A remote provider may receive questions and literature excerpts. For a model running on the host, use an address reachable from the container. Inside the container, `localhost` refers to the container itself.

## Keep and share results

The image runs the Dash web app under Gunicorn as a non-root user (UID 1000). It includes the ChromaDB embedding model and tokenizer cache. To retain the web cache across container replacements, use the same named volume on each run.

```bash
docker run --rm -p 127.0.0.1:8050:8050 \
  -v netmedex_cache:/app/webapp/cache \
  lsbnb/netmedex:latest
```

Export important results separately. Choose **HTML** for an interactive network, **XGMML** for Cytoscape, **RIS** for references or **PubTator** to reuse annotations. Graph uploads from trusted `.pkl` files are disabled by default.

Use **Save** in NEXIA to download an offline HTML report with graph views, conversation and research history. Review it before sharing. It can include earlier messages and graph data outside the visible selection.

[Source code](https://github.com/lsbnb/NetMedEx) · [Report an issue](https://github.com/lsbnb/NetMedEx/issues) · [MIT License](https://github.com/lsbnb/NetMedEx/blob/main/LICENSE)

LSBNB, Institute of Information Science, Academia Sinica, Taiwan
