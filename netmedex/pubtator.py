from __future__ import annotations

# https://www.ncbi.nlm.nih.gov/research/pubtator3/api
import asyncio
import logging
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from queue import Queue
from typing import Any, Literal

import aiohttp
import aiometer
from aiohttp import ClientResponse, ClientSession
from tenacity import retry, retry_if_exception, stop_after_attempt, wait_exponential
from tqdm.auto import tqdm

from netmedex.biocjson_parser import biocjson_to_pubtator
from netmedex.exceptions import EmptyInput, NoArticles, RetryableError, UnsuccessfulRequest
from netmedex.pubtator_data import PubTatorArticle, PubTatorCollection
from netmedex.pubtator_parser import PubTatorIterator
from netmedex.types import T
from netmedex.utils import config_logger

# API GET limit: 100
PMID_REQUEST_SIZE = 100
# Fall back to "search" if "cite" failed
FALLBACK_SEARCH = True

PUBTATOR_SEARCH_URL = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api/search/"
PUBTATOR_CITE_URL = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api/cite/tsv"

# Users post no more than three requests per second
# https://www.ncbi.nlm.nih.gov/research/pubtator3/api
MAX_CONCURRENT_REQUESTS = 3
REQUEST_INTERVAL = 0.8


def _timeout_value(env_name: str, default: float) -> float:
    try:
        return max(1.0, float(os.getenv(env_name, str(default))))
    except ValueError:
        return default


PUBTATOR_TIMEOUT_TOTAL = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_TOTAL", 180.0)
PUBTATOR_TIMEOUT_CONNECT = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_CONNECT", 30.0)
PUBTATOR_TIMEOUT_SOCK_READ = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_SOCK_READ", 120.0)

PUBTATOR_RETRY_ERRORS = {
    # Error code: custom error message
    408: "Please retry later",  # Request Timeout
    429: "Too many requests. Please run this program later.",  # Too Many Requests
    500: "Please retry later",  # Internal Server Error
    502: "Possibly too many articles. Please try more specific queries.",  # Bad Gateway
    503: "Please retry later",  # Service Unavailable
    504: "Please retry later",  # Gateway Timeout
}

# Full text annotation is only availabe in `biocxml` and `biocjson` formats
# RESPONSE_FORMAT = ["pubtator", "biocxml", "biocjson"][2]
logger = logging.getLogger(__name__)
config_logger(is_debug=False)


def _pubtator_timeout() -> aiohttp.ClientTimeout:
    from netmedex.utils import get_network_profile_params

    net_params = get_network_profile_params()
    total_t = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_TOTAL", net_params["pubtator_total_timeout"])
    connect_t = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_CONNECT", net_params["pubtator_connect_timeout"])
    read_t = _timeout_value("NETMEDEX_PUBTATOR_TIMEOUT_SOCK_READ", net_params["pubtator_read_timeout"])

    return aiohttp.ClientTimeout(
        total=total_t,
        connect=connect_t,
        sock_read=read_t,
    )


# "Mechanism focus" (web Search panel): this AND group is appended to a text query to prefer
# mechanistic papers. Tested on 6 topics (2026-12): it helps where the top papers are mostly
# clinical (diet, exercise) and hurts where they are already mechanistic, so it is opt-in.
# If it leaves fewer than MIN_MECHANISM_FOCUS_ARTICLES papers, the query runs without it.
MECHANISM_FOCUS_CLAUSE = (
    '("signaling pathway" OR "molecular mechanism" OR "mechanism of action" '
    'OR "network pharmacology" OR "regulatory network")'
)
MIN_MECHANISM_FOCUS_ARTICLES = 20


def with_mechanism_focus(query: str) -> str:
    query = (query or "").strip()
    if not query or MECHANISM_FOCUS_CLAUSE in query:
        return query
    return f"({query}) AND {MECHANISM_FOCUS_CLAUSE}"


def without_mechanism_focus(query: str) -> str | None:
    suffix = f" AND {MECHANISM_FOCUS_CLAUSE}"
    q = (query or "").strip()
    if not q.endswith(suffix):
        return None
    base = q[: -len(suffix)].strip()
    return base[1:-1].strip() if base.startswith("(") and base.endswith(")") else base


def _split_top_level_and(query: str) -> list[str]:
    """Split a boolean query on top-level AND operators (outside parentheses and quotes)."""
    import re

    clauses: list[str] = []
    depth = 0
    in_quotes = False
    i = 0
    start = 0
    n = len(query)
    while i < n:
        ch = query[i]
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif depth == 0 and re.match(r"\s+AND\s+", query[i:], flags=re.IGNORECASE):
                m = re.match(r"\s+AND\s+", query[i:], flags=re.IGNORECASE)
                assert m is not None
                clause = query[start:i].strip()
                if clause:
                    clauses.append(clause)
                i += m.end()
                start = i
                continue
        i += 1
    tail = query[start:].strip()
    if tail:
        clauses.append(tail)
    return clauses


def _relax_zero_hit_query(query: str) -> list[str]:
    """Generate progressively broader boolean queries when an initial query returns 0 articles."""
    import re

    candidates: list[str] = []

    def _add(q: str) -> None:
        q = q.strip()
        if q and q != query and q not in candidates:
            candidates.append(q)

    # 1. Decompose quoted modifier-qualified phrases like "sorafenib-resistant hepatocellular carcinoma"
    decomposed = re.sub(
        r'"([A-Za-z0-9]{3,})(?:-|\s+)(?:resistant|insensitive|refractory|tolerant|induced|associated|related|mediated|dependent|driven)\s+([^"]+)"',
        r'("\1" AND "\2")',
        query,
        flags=re.IGNORECASE,
    )
    _add(decomposed)

    base = decomposed if decomposed != query else query
    clauses = _split_top_level_and(base)
    if len(clauses) >= 2:
        def _is_tag_or_family_clause(c: str) -> bool:
            c_up = c.upper()
            if c_up in {"@GENE", "@CHEMICAL", "@DISEASE", "@SPECIES", "@VARIANT", "@CELLLINE"}:
                return True
            if "@GENE" in c_up or "@CHEMICAL" in c_up or "MIRNA" in c_up or "MICRORNA" in c_up or "LNCRNA" in c_up:
                return True
            return False

        entity_clauses = [c for c in clauses if not _is_tag_or_family_clause(c)]
        other_clauses = [c for c in clauses if _is_tag_or_family_clause(c)]

        # 2. If multiple distinct entity/disease clauses are AND-ed together, group them with OR
        if len(entity_clauses) >= 2:
            or_entities = f"({' OR '.join(entity_clauses)})"
            if other_clauses:
                _add(f"{or_entities} AND {' AND '.join(other_clauses)}")
            _add(or_entities)

        # 3. Drop standalone @TAG clauses
        non_bare_tag = [
            c for c in clauses
            if c.strip().upper() not in {"@GENE", "@CHEMICAL", "@DISEASE", "@SPECIES", "@VARIANT", "@CELLLINE"}
        ]
        if 1 <= len(non_bare_tag) < len(clauses):
            _add(" AND ".join(non_bare_tag))

    return candidates


def _dedupe_pmids(pmids: Sequence[str | int]) -> list[str]:
    seen = set()
    deduped = []
    for pmid in pmids:
        value = str(pmid).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped


class PubTatorAPI:
    """Retrieve PubMed articles with entity annotations via PubTator3 API.

    Input either a free-text PubMed query (e.g. '"COVID-19" AND "PON1"') or a
    list of PubMed IDs (PMIDs).

    After creating a `PubTatorAPI` instance, **remember to call
    `run` for synchronous execution** or **`arun` for asynchronous execution**
    to actually fetch the requested articles.

    Args:
        query (str | None):
            A free-text search query for PubMed articles. Mutually exclusive with `pmid_list`.
        pmid_list (Sequence[str | int] | None):
            A list of PubMed IDs to directly fetch annotations. Mutually exclusive with `query`.
        sort (Literal["score", "date"]):
            Sorting method for search results; "score" for relevance, "date" for most recent. Defaults to "score".
        request_format (Literal["biocjson", "pubtator"]):
            Format of the response. "biocjson" responses contain extra info for each article. Defaults to "biocjson".
        max_articles (int):
            Maximum number of articles to retrieve. Defaults to 1000.
        full_text (bool):
            Whether to request full-text annotations (available only in `biocjson`). Defaults to False.
        return_pmid_only (bool):
            Whether to return only the list of PMIDs without fetching full annotations. Defaults to False.
        queue (Queue | None):
            Optional queue for progress messaging (e.g., for UI or frontend logging).
    """

    def __init__(
        self,
        query: str | None = None,
        pmid_list: Sequence[str | int] | None = None,
        sort: Literal["score", "date"] = "score",
        request_format: Literal["biocjson", "pubtator"] = "biocjson",
        max_articles: int = 1000,
        full_text: bool = False,
        return_pmid_only: bool = False,
        queue: Queue | None = None,
    ):
        self.query = query
        self.pmid_list = [pmid for pmid in pmid_list if pmid] if pmid_list is not None else None
        self.max_articles = max_articles
        self.full_text = full_text
        self.return_pmid_only = return_pmid_only
        self.queue = queue if isinstance(queue, Queue) else None
        self.sort: Literal["score", "date"] = sort
        self.response_format: Literal["biocjson", "pubtator"] = request_format
        # self.api_method: Literal["search", "cite"] = "cite" if sort == "date" else "search"

        # TODO: `cite` often fails when the number of articles exceeds ~7000
        # Always use `search`
        self.api_method: Literal["search", "cite"] = "search"

    def run(self):
        return asyncio.run(self._run())

    async def arun(self):
        return await asyncio.create_task(self._run())

    async def _run(self):
        if self.query is not None and self.pmid_list is not None:
            raise ValueError("Only one of `query` and `pmid_list` may be provided.")

        pmid_list = None
        # Searchy by free-text
        if self.query is not None:
            self.query = self.query.strip()
            if not self.query:
                raise EmptyInput
            pmid_list = await self.get_query_results(self.query)
        # Search by PMID list
        elif self.pmid_list is not None:
            if not self.pmid_list:
                raise EmptyInput
            pmid_list = [str(pmid) for pmid in self.pmid_list]

        if not pmid_list:
            raise NoArticles

        original_pmid_count = len(pmid_list)
        pmid_list = _dedupe_pmids(pmid_list)
        if len(pmid_list) < original_pmid_count:
            logger.info(
                "Removed %s duplicate PMID(s) before annotation fetch",
                original_pmid_count - len(pmid_list),
            )

        if self.return_pmid_only:
            return PubTatorCollection(
                headers=[], articles=[], metadata={"pmid_list": pmid_list[: self.max_articles]}
            )

        # --- Dynamic Batch Loading Loop ---
        articles: list[PubTatorArticle] = []
        all_records = []
        raw_biocjson = None

        initial_size = min(len(pmid_list), int(self.max_articles * 1.1) + 2)
        current_index = initial_size
        pmids_to_fetch = pmid_list[:initial_size]

        while True:
            if not pmids_to_fetch:
                break

            responses = await self.batch_publication_search(pmids_to_fetch)

            # Parse responses
            batch_articles = []
            if self.response_format == "biocjson":
                for res_json in responses:
                    batch_articles.extend(
                        biocjson_to_pubtator(
                            res_json=res_json,
                            full_text=self.full_text,
                        )
                    )
                    all_records.extend(res_json.get("PubTator3", []))
            elif self.response_format == "pubtator":
                for result in responses:
                    batch_articles.extend(
                        [article for article in PubTatorIterator(result) if article is not None]
                    )

            articles.extend(batch_articles)

            # Check if we have enough articles
            if len(articles) >= self.max_articles:
                articles = articles[: self.max_articles]
                allowed_pmids = {a.pmid for a in articles}
                all_records = [r for r in all_records if str(r.get("pmid")) in allowed_pmids]
                break

            needed = self.max_articles - len(articles)
            if current_index >= len(pmid_list):
                break

            # Fetch needed + buffer
            next_size = min(len(pmid_list) - current_index, int(needed * 1.2) + 2)
            pmids_to_fetch = pmid_list[current_index : current_index + next_size]
            current_index += next_size

        if self.response_format == "biocjson":
            raw_biocjson = {"PubTator3": all_records}

        if len(articles) < self.max_articles and len(pmid_list) > len(articles):
            logger.warning(
                "PubTator returned parsed annotations for %s/%s requested PMID(s) after checking all candidate PMIDs",
                len(articles),
                self.max_articles,
            )

        if self.queue is not None:
            self.queue.put(None)

        return PubTatorCollection(
            headers=[],
            articles=articles,
            metadata={
                "pmid_list": [a.pmid for a in articles] if self.query is not None else pmid_list
            },
            raw_biocjson=raw_biocjson,
        )

    async def get_query_results(self, query: str):
        logger.info(f"Query: {query}")
        article_list: list[str] = []
        async with ClientSession(timeout=_pubtator_timeout()) as session:
            if self.api_method == "search":
                article_list = await self._handle_query_search(query, session=session)
            elif self.api_method == "cite":
                article_list = await self._handle_query_cite(query, session=session)

        return article_list

    async def _handle_query_search(self, query: str, session: ClientSession):
        res_json = await send_search_query(query, self.sort, session=session)

        total_articles = int(res_json["count"])
        base_query = without_mechanism_focus(query)
        if base_query and total_articles < MIN_MECHANISM_FOCUS_ARTICLES:
            broader = await send_search_query(base_query, self.sort, session=session)
            if int(broader["count"]) > total_articles:
                logger.info(
                    f"Mechanism focus left {total_articles} articles; searching without it: "
                    f"'{base_query}' ({broader['count']} articles)"
                )
                res_json, query, self.query = broader, base_query, base_query
                total_articles = int(res_json["count"])
        if total_articles == 0:
            for relaxed_query in _relax_zero_hit_query(query):
                logger.info(f"Initial query returned 0 articles; trying relaxed query: {relaxed_query}")
                res_json = await send_search_query(relaxed_query, self.sort, session=session)
                total_articles = int(res_json["count"])
                if total_articles > 0:
                    logger.info(
                        f"Relaxed query matched {total_articles} articles: '{query}' -> '{relaxed_query}'"
                    )
                    query = relaxed_query
                    self.query = relaxed_query
                    break

        collected_article_ids: list[str] = []
        page_size = int(res_json["page_size"])
        collected_article_ids.extend(get_article_ids(res_json))

        # Request more PMIDs as candidates (e.g. 1.3x max_articles + 10)
        buffered_max = int(self.max_articles * 1.3) + 10
        n_articles_to_request = get_n_articles(buffered_max, total_articles)
        if n_articles_to_request <= page_size:
            return collected_article_ids[:n_articles_to_request]

        num_page = n_articles_to_request // page_size
        if n_articles_to_request % page_size > 0:
            num_page += 1
        pages = range(2, num_page + 1)

        # Get search results in different pages until the max_articles is reached
        if self.return_pmid_only:
            logger.info("Step 1/1: Requesting article PMIDs...")
        else:
            logger.info("Step 1/2: Requesting article PMIDs...")

        async def each_request(page, pbar):
            article_ids = get_article_ids(
                await send_search_query_with_page(query, page, self.sort, session)
            )

            # Display progress
            update = page_size
            if pbar.n + page_size > pbar.total:
                update = pbar.total - pbar.n
            pbar.update(update)

            if self.queue is not None:
                # For frontend display
                self.queue.put(progress_message("search-search", pbar.n, pbar.total))

            return article_ids

        with tqdm(total=n_articles_to_request, file=sys.stdout) as pbar:
            article_id_lists = await batch_request([partial(each_request, p, pbar) for p in pages])
            if len(article_id_lists) != len(pages):
                logger.error(
                    f"Missing output: expected {len(article_id_lists)} batch outputs but only have {len(pages)}."
                )
            pbar.n = pbar.total
            if self.queue is not None:
                self.queue.put(progress_message("search-search", pbar.n, pbar.total))

        for article_ids in article_id_lists:
            collected_article_ids.extend(article_ids)

        return collected_article_ids[:n_articles_to_request]

    async def _handle_query_cite(self, query: str, session: ClientSession):
        if self.return_pmid_only:
            logger.info("Step 1/1: Requesting article PMIDs...")
        else:
            logger.info("Step 1/2: Requesting article PMIDs...")
        try:
            res_text = await send_cite_query(query, session=session)
        except (UnsuccessfulRequest, TypeError) as e:
            # TypeError happens if no response is returned
            if FALLBACK_SEARCH:
                logger.warning("Fetching articles by 'cite' method failed. Switch to 'search'.")
                return await self._handle_query_search(query, session=session)
            else:
                raise e

        pmid_list = parse_cite_response(res_text)
        buffered_max = int(self.max_articles * 1.3) + 10
        n_articles_to_request = get_n_articles(buffered_max, len(pmid_list))

        with tqdm(total=n_articles_to_request, file=sys.stdout) as pbar:
            pbar.n = pbar.total

        if self.queue is not None:
            self.queue.put(
                progress_message("search-cite", n_articles_to_request, n_articles_to_request)
            )

        return pmid_list[:n_articles_to_request]

    async def batch_publication_search(self, pmid_list: Sequence[str]):
        if self.query is None:
            logger.info("Step 1/1: Requesting article annotations...")
        else:
            logger.info("Step 2/2: Requesting article annotations...")

        async with ClientSession(timeout=_pubtator_timeout()) as session:

            async def each_request(batch, pbar):
                pmid_start = batch * PMID_REQUEST_SIZE
                pmid_end = pmid_start + PMID_REQUEST_SIZE
                if pmid_end >= len(pmid_list):
                    pmid_end = None

                res_txt_or_json = await send_publication_request(
                    pmid_string=",".join(pmid_list[pmid_start:pmid_end]),
                    article_id_type="pmids",
                    format=self.response_format,
                    full_text=self.full_text,
                    session=session,
                )

                # Display progress
                update = PMID_REQUEST_SIZE
                if pbar.n + PMID_REQUEST_SIZE > pbar.total:
                    update = pbar.total - pbar.n
                pbar.update(update)

                if self.queue is not None:
                    # For frontend display
                    self.queue.put(progress_message("get", pbar.n, pbar.total))

                return res_txt_or_json

            num_articles = len(pmid_list)
            with tqdm(total=num_articles, file=sys.stdout) as pbar:
                num_batch = num_articles // PMID_REQUEST_SIZE
                if num_articles % PMID_REQUEST_SIZE > 0:
                    num_batch += 1
                batches = range(0, num_batch)

                res_list = await batch_request(
                    [partial(each_request, batch, pbar) for batch in batches],
                )

                if len(res_list) != len(batches):
                    logger.error(
                        f"Missing output: expected {len(res_list)} batch outputs but only have {len(batches)}."
                    )
                pbar.n = pbar.total
                if self.queue is not None:
                    self.queue.put(progress_message("get", pbar.n, pbar.total))

        return res_list


async def send_search_query(
    query: str,
    sort: Literal["score", "date"],
    session: ClientSession,
):
    params = {"text": query, "limit": 100}
    if sort == "score":
        params["sort"] = "score desc"
    elif sort == "date":
        params["sort"] = "date desc"
    return await request_pubtator3(
        PUBTATOR_SEARCH_URL,
        params=params,
        session=session,
        is_json=True,
    )


async def send_cite_query(
    query: str,
    session: ClientSession,
):
    return await request_pubtator3(
        PUBTATOR_CITE_URL,
        params={"text": query},
        session=session,
        is_json=False,
    )


async def send_search_query_with_page(
    query: str,
    page: int,
    sort: Literal["score", "date"],
    session: ClientSession,
):
    url = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api/search/"
    if sort == "score":
        params = {"text": query, "sort": "score desc", "page": page, "limit": 100}
    elif sort == "date":
        params = {"text": query, "sort": "date desc", "page": page, "limit": 100}
    return await request_pubtator3(url, params, session, is_json=True)


async def send_publication_request(
    pmid_string: str,
    article_id_type: Literal["pmids", "pmcids"],
    format: Literal["biocjson", "pubtator"],
    full_text: bool,
    session: ClientSession,
):
    url = f"https://www.ncbi.nlm.nih.gov/research/pubtator3-api/publications/export/{format}"
    params = {article_id_type: pmid_string}
    if full_text:
        params["full"] = "true"

    if format == "biocjson":
        is_json = True
    elif format == "pubtator":
        is_json = False

    return await request_pubtator3(url, params, session, is_json=is_json)


def get_n_articles(max_articles: int, total_articles: int):
    logger.info(f"Find {total_articles} articles")
    n_articles_to_request = max_articles if total_articles > max_articles else total_articles
    logger.info(f"Requesting {n_articles_to_request} articles...")
    return n_articles_to_request


def get_article_ids(res_json: Any):
    return [str(article.get("pmid")) for article in res_json["results"]]


def parse_cite_response(res_text: str):
    pmid_list: list[str] = []
    for line in res_text.split("\n"):
        if line.startswith("#") or line == "":
            continue
        # [pmid, title, journal]
        pmid = line.split("\t")[0]
        pmid_list.append(pmid)
    return pmid_list


def check_if_need_retry(res: ClientResponse):
    if res.status == 200:
        return

    if (error_msg := PUBTATOR_RETRY_ERRORS.get(res.status, None)) is not None:
        logger.warning(f"Request error occurred in input: {res.url} Retrying.")
        raise RetryableError(error_msg)
    else:
        logger.warning(f"Request error occurred in input: {res.url} Retrying.")
        raise UnsuccessfulRequest()


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=5, max=10),
    reraise=True,
    retry=retry_if_exception(
        lambda e: isinstance(e, (RetryableError, aiohttp.ClientError, asyncio.TimeoutError))
    ),
)
async def request_pubtator3(
    url: str,
    params: Any,
    session: ClientSession,
    is_json: bool = True,
) -> Any:
    try:
        async with session.get(url, params=params) as res:
            check_if_need_retry(res)
            try:
                if is_json:
                    result = await res.json()
                else:
                    result = await res.text()
            except Exception as e:
                msg = f"Failed to parse response: {res.url} Error: {e}"
                logger.warning(f"{msg} Retrying.")
                raise RetryableError(msg)
    except TimeoutError as exc:
        msg = "PubTator request timed out. Please retry later or use a more specific query."
        logger.warning(f"{msg} URL: {url}")
        raise RetryableError(msg) from exc

    return result


def progress_message(status, progress, total):
    return f"{status}/{progress}/{total}"


async def batch_request(
    jobs: Sequence[Callable[[], Awaitable[T]]],
) -> list[T]:
    return await aiometer.run_all(
        jobs,
        max_at_once=MAX_CONCURRENT_REQUESTS,
        max_per_second=1 / REQUEST_INTERVAL,
    )
