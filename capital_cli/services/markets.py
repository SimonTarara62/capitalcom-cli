"""MarketService — market data reads (search, details, prices, sentiment, navigation).

Presentation-free: each method moves the request-building + HTTP call out of
``cli/market_cmds.py`` and returns the parsed JSON. No Typer/Rich/output here.
"""

from __future__ import annotations

from typing import Any

from capital_cli.core.http_client import get_client
from capital_cli.core.paths import item_path
from capital_cli.core.session import get_session_manager

# The broker accepts at most 50 items per request in ``epics`` (GET /markets,
# error.too-many.epics) and ``marketIds`` (GET /clientsentiment). Longer lists
# are sent in chunks of this size and the results are merged in order.
MAX_ITEMS_PER_REQUEST = 50


def _chunks(items: list[str]) -> list[list[str]]:
    return [
        items[i : i + MAX_ITEMS_PER_REQUEST] for i in range(0, len(items), MAX_ITEMS_PER_REQUEST)
    ]


class MarketService:
    async def search(
        self,
        term: str | None = None,
        *,
        epics: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Search markets by term or EPICs (results truncated client-side to ``limit``).

        More than 50 EPICs are fetched in requests of 50 and the results are
        joined in order: ``marketDetails`` (the broker's answer to an EPIC list)
        is concatenated; ``markets`` (the answer when a search term is given,
        which the broker then prefers over the EPIC list) is joined without
        repeating an EPIC.
        """
        await get_session_manager().ensure_logged_in()
        client = get_client()
        params: dict[str, Any] = {}
        if term:
            params["searchTerm"] = term
        epic_list = [e.strip() for e in epics.split(",") if e.strip()] if epics else []
        if len(epic_list) <= MAX_ITEMS_PER_REQUEST:
            if epics:
                params["epics"] = epics
            data = (await client.get("/markets", params=params)).json()
            return {**data, "markets": data.get("markets", [])[:limit]}

        merged: dict[str, Any] = {}
        details: list[Any] = []
        markets: list[Any] = []
        seen: set[Any] = set()
        for chunk in _chunks(epic_list):
            data = (
                await client.get("/markets", params={**params, "epics": ",".join(chunk)})
            ).json()
            merged = merged or data
            details.extend(data.get("marketDetails", []))
            for market in data.get("markets", []):
                key = market.get("epic") if isinstance(market, dict) else None
                if key is None or key not in seen:
                    seen.add(key)
                    markets.append(market)
        if details or "marketDetails" in merged:
            merged = {**merged, "marketDetails": details}
        return {**merged, "markets": markets[:limit]}

    async def get(self, epic: str) -> dict[str, Any]:
        """Get full market details and dealing rules for an EPIC."""
        path = item_path("/markets", epic=epic)
        await get_session_manager().ensure_logged_in()
        client = get_client()
        return (await client.get(path)).json()

    async def prices(
        self,
        epic: str,
        *,
        resolution: str = "MINUTE_15",
        max_candles: int = 200,
        from_date: str | None = None,
        to_date: str | None = None,
    ) -> dict[str, Any]:
        """Get historical OHLC prices for an EPIC."""
        path = item_path("/prices", epic=epic)
        await get_session_manager().ensure_logged_in()
        client = get_client()
        params: dict[str, Any] = {"resolution": resolution, "max": max_candles}
        if from_date:
            params["from"] = from_date
        if to_date:
            params["to"] = to_date
        return (await client.get(path, params=params)).json()

    async def sentiment(self, market_ids: list[str]) -> dict[str, Any]:
        """Get client sentiment for one market (single-id path) or several (batch).

        More than 50 ids are fetched in requests of 50 and the
        ``clientSentiments`` lists are joined in order.
        """
        single = (
            item_path("/clientsentiment", market_ids=market_ids[0])
            if len(market_ids) == 1
            else None
        )
        await get_session_manager().ensure_logged_in()
        client = get_client()
        if single:
            return (await client.get(single)).json()
        if len(market_ids) <= MAX_ITEMS_PER_REQUEST:
            return (
                await client.get("/clientsentiment", params={"marketIds": ",".join(market_ids)})
            ).json()

        merged: dict[str, Any] = {}
        sentiments: list[Any] = []
        for chunk in _chunks(market_ids):
            data = (
                await client.get("/clientsentiment", params={"marketIds": ",".join(chunk)})
            ).json()
            merged = merged or data
            sentiments.extend(data.get("clientSentiments", []))
        return {**merged, "clientSentiments": sentiments}

    async def navigation_root(self) -> dict[str, Any]:
        """Get the root market-navigation tree."""
        await get_session_manager().ensure_logged_in()
        client = get_client()
        return (await client.get("/marketnavigation")).json()

    async def navigation_node(self, node_id: str, *, limit: int | None = None) -> dict[str, Any]:
        """Get child nodes/markets under a navigation node."""
        path = item_path("/marketnavigation", node_id=node_id)
        await get_session_manager().ensure_logged_in()
        client = get_client()
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = limit
        return (await client.get(path, params=params)).json()
