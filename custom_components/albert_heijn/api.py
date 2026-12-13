"""Async client for the (unofficial) Albert Heijn mobile API."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from .const import (
    BASKET_OPERATION,
    BASKET_QUERY,
    CLIENT_ID,
    DEFAULT_FULL_BOOKLET_TARGET,
    DEFAULT_HEADERS,
    DELIVERIES_OPERATION,
    DELIVERIES_QUERY,
    DELIVERY_DETAILS_OPERATION,
    DELIVERY_DETAILS_QUERY,
    GRAPHQL_URL,
    KOOPZEGELS_OPERATION,
    KOOPZEGELS_QUERY,
    LIST_WRITE_BATCH_SIZE,
    MEMBER_ID_OPERATION,
    MEMBER_ID_QUERY,
    MILES_OPERATION,
    MILES_QUERY,
    PREMIUM_SAVINGS_OPERATION,
    PREMIUM_SAVINGS_QUERY,
    RECEIPTS_OPERATION,
    RECEIPTS_PAGE_LIMIT,
    RECEIPTS_QUERY,
    REQUEST_TIMEOUT,
    SAVING_GOAL_OPERATION,
    SAVING_GOAL_QUERY,
    SETTLEMENTS_OPERATION,
    SETTLEMENTS_QUERY,
    SHOPPINGLIST_ITEMS_URL,
    STOPS_LEFT_OPERATION,
    STOPS_LEFT_QUERY,
    TOKEN_EXPIRY_MARGIN,
    TOKEN_REFRESH_URL,
    TOKEN_URL,
    TRACK_AND_TRACE_OPERATION,
    TRACK_AND_TRACE_QUERY,
)

_LOGGER = logging.getLogger(__name__)


class AhApiError(Exception):
    """The AH API returned an unexpected response."""


class AhAuthError(AhApiError):
    """Authentication with the AH API failed."""


@dataclass(frozen=True)
class KoopzegelsData:
    """Normalised koopzegels balance."""

    payout: float
    invested: float
    interest: float
    stamp_count: int
    booklet_stamps: int
    full_booklets: int
    full_booklet_target: int = DEFAULT_FULL_BOOKLET_TARGET

    @property
    def stamps_until_next_booklet(self) -> int:
        """Stamps still needed to fill the current booklet."""
        return max(0, self.full_booklet_target - self.booklet_stamps)


@dataclass(frozen=True)
class ReceiptSummary:
    """One in-store receipt, as listed by the receipts query."""

    transaction_id: str
    moment: str  # ISO datetime string as returned by the API
    total: float


@dataclass(frozen=True)
class SavingGoalInfo:
    """The koopzegels saving goal, when one is set."""

    name: str | None
    amount: float


@dataclass(frozen=True)
class BasketInfo:
    """Summary of the current webshop basket."""

    quantity: int
    total: float


@dataclass(frozen=True)
class DeliveryInfo:
    """A (planned) delivery slot from an order fulfillment."""

    order_id: int | None
    date: str  # YYYY-MM-DD
    start_time: str | None  # HH:MM
    end_time: str | None
    status: str | None
    # Only filled by the detailed query that the delivery fast lane uses.
    status_description: str | None = None
    message: str | None = None
    estimated: str | None = None  # estimated arrival, as the API returns it


@dataclass(frozen=True)
class TrackAndTrace:
    """Track & trace of one order: what the app shows shortly before delivery.

    Times are the raw API strings; the coordinator turns them into datetimes.
    """

    type: str | None = None
    message: str | None = None
    eta_type: str | None = None
    eta_start: str | None = None
    eta_end: str | None = None
    delivered_at: str | None = None


@dataclass(frozen=True)
class AhListItem:
    """One line on the AH shopping list ("Mijn lijst").

    The description doubles as the item's identity: the API merges writes by
    description (free text) or product, and keeps descriptions unique.
    """

    description: str
    checked: bool
    product_id: int | None = None
    quantity: int = 1


def _money_value(value: Any) -> float:
    """Accept both a flat number and nested ``{"amount": {"amount": x}}`` shapes."""
    while isinstance(value, dict):
        value = value.get("amount")
    return float(value)


def parse_receipts(data: dict[str, Any]) -> list[ReceiptSummary]:
    """Map the posReceiptsPage GraphQL payload onto :class:`ReceiptSummary` items."""
    try:
        items = (data.get("posReceiptsPage") or {}).get("posReceipts") or []
        return [
            ReceiptSummary(
                transaction_id=str(item["id"]),
                moment=str(item["dateTime"]),
                total=_money_value(item["totalAmount"]),
            )
            for item in items
        ]
    except (KeyError, TypeError, ValueError) as err:
        raise AhApiError(f"Unexpected receipts response: {err!r}") from err


def _text(value: Any) -> str | None:
    """A non-empty string, or None: the API mixes nulls and empty strings."""
    return str(value) if value not in (None, "") else None


def parse_deliveries(data: dict[str, Any]) -> list[DeliveryInfo]:
    """Map the fulfillments GraphQL payload onto :class:`DeliveryInfo` items.

    Handles both the plain and the detailed query; the extra fields of the
    latter stay None when they are absent.
    """
    try:
        fulfillments = (data.get("orderFulfillments") or {}).get("result") or []
        deliveries = []
        for item in fulfillments:
            delivery = item.get("delivery") or {}
            slot = delivery.get("slot") or {}
            if not slot.get("date"):
                continue
            deliveries.append(
                DeliveryInfo(
                    order_id=item.get("orderId"),
                    date=str(slot["date"]),
                    start_time=slot.get("startTime"),
                    end_time=slot.get("endTime"),
                    status=delivery.get("status"),
                    status_description=_text(item.get("statusDescription")),
                    message=_text(delivery.get("deliveryMessage")),
                    estimated=_text((delivery.get("eta") or {}).get("estimated")),
                )
            )
        return deliveries
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise AhApiError(f"Unexpected fulfillments response: {err!r}") from err


def parse_track_and_trace(data: dict[str, Any]) -> TrackAndTrace | None:
    """Map the order track & trace payload onto :class:`TrackAndTrace`.

    None when the order has no track & trace (yet).
    """
    try:
        trace = ((data.get("order") or {}).get("delivery") or {}).get("trackAndTraceV2")
        if not trace:
            return None
        eta = trace.get("etaBlock") or {}
        eta_range = eta.get("range") or {}
        return TrackAndTrace(
            type=_text(trace.get("type")),
            message=_text(trace.get("message")),
            eta_type=_text(eta.get("type")),
            eta_start=_text(eta_range.get("start")),
            eta_end=_text(eta_range.get("end")),
            delivered_at=_text(trace.get("realisedDeliveryTime")),
        )
    except (AttributeError, TypeError) as err:
        raise AhApiError(f"Unexpected track and trace response: {err!r}") from err


def parse_stops_left(data: dict[str, Any]) -> int | None:
    """How many stops the driver makes before this order; None when unknown.

    A negative count is treated as unknown: what it would mean is unclear.
    """
    try:
        trace = ((data.get("order") or {}).get("delivery") or {}).get("trackAndTraceV2") or {}
        value = trace.get("stopsLeftBeforeThisOrder")
        if value is None:
            return None
        stops = int(value)
    except (AttributeError, TypeError, ValueError) as err:
        raise AhApiError(f"Unexpected stops left response: {err!r}") from err
    return stops if stops >= 0 else None


def parse_koopzegels(data: dict[str, Any]) -> KoopzegelsData:
    """Map the GraphQL ``data`` payload onto :class:`KoopzegelsData`.

    Schema-dependent, together with the query constants in const.py.
    """
    try:
        balance = data["purchaseStampBalance"]
        points = balance["points"]
        money = balance["money"]
        target = ((balance.get("constants") or {}).get("fullBookletTarget") or {}).get(
            "points"
        ) or DEFAULT_FULL_BOOKLET_TARGET
        return KoopzegelsData(
            payout=float(money["payout"]["amount"]),
            invested=float(money["invested"]["amount"]),
            interest=float(money["interest"]["amount"]),
            stamp_count=int(points["totalPoints"]),
            booklet_stamps=int(points["currentBookletPoints"]),
            full_booklets=int(points["fullBooklets"]),
            full_booklet_target=int(target),
        )
    except (KeyError, TypeError, ValueError) as err:
        raise AhApiError(f"Unexpected koopzegels response: {err!r}") from err


def parse_list_items(data: Any) -> list[AhListItem]:
    """Map the shoppinglist v2 GET payload onto :class:`AhListItem` items."""
    try:
        return [
            AhListItem(
                description=str(item.get("description") or ""),
                checked=bool(item.get("strikedthrough")),
                product_id=item.get("productId"),
                quantity=int(item.get("quantity") or 1),
            )
            for item in (data or {}).get("items") or []
        ]
    except (AttributeError, KeyError, TypeError, ValueError) as err:
        raise AhApiError(f"Unexpected list items response: {err!r}") from err


def _list_write_entry(item: AhListItem, *, quantity: int | None = None, checked: bool | None = None) -> dict[str, Any]:
    """An item in the v2 *write* shape (which differs from the read shape)."""
    entry: dict[str, Any] = {
        "description": item.description,
        "quantity": item.quantity if quantity is None else quantity,
        "type": "SHOPPABLE",
        "originCode": "PRD",
        "strikeThrough": item.checked if checked is None else checked,
    }
    if item.product_id is not None:
        entry["productId"] = item.product_id
    return entry


class AhApiClient:
    """Thin async wrapper over the AH token endpoints and GraphQL API."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh_token: str | None = None,
        token_updated_callback: Callable[[str], None] | None = None,
    ) -> None:
        self._session = session
        self._refresh_token = refresh_token
        self._token_updated_callback = token_updated_callback
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def refresh_token(self) -> str | None:
        """The current refresh token (persist this)."""
        return self._refresh_token

    async def async_exchange_code(self, code: str) -> str:
        """Exchange a one-time login code for tokens; returns the refresh token."""
        data = await self._async_token_request(TOKEN_URL, {"clientId": CLIENT_ID, "code": code})
        self._store_tokens(data)
        assert self._refresh_token is not None
        return self._refresh_token

    async def async_refresh(self) -> None:
        """Refresh the access token using the stored refresh token."""
        if not self._refresh_token:
            raise AhAuthError("No refresh token available")
        data = await self._async_token_request(
            TOKEN_REFRESH_URL, {"clientId": CLIENT_ID, "refreshToken": self._refresh_token}
        )
        self._store_tokens(data)

    async def async_get_member_id(self) -> str:
        """Return the AH member id of the authenticated account."""
        data = await self._async_graphql(MEMBER_ID_OPERATION, MEMBER_ID_QUERY)
        member_id = (data.get("member") or {}).get("id")
        if member_id is None:
            raise AhApiError("No member id in response")
        return str(member_id)

    async def async_get_koopzegels(self) -> KoopzegelsData:
        """Fetch the current koopzegels balance."""
        data = await self._async_graphql(KOOPZEGELS_OPERATION, KOOPZEGELS_QUERY)
        return parse_koopzegels(data)

    async def async_get_receipts(self) -> list[ReceiptSummary]:
        """Fetch the list of in-store receipts."""
        data = await self._async_graphql(
            RECEIPTS_OPERATION, RECEIPTS_QUERY, {"offset": 0, "limit": RECEIPTS_PAGE_LIMIT}
        )
        return parse_receipts(data)

    async def async_get_deliveries(self, detailed: bool = False) -> list[DeliveryInfo]:
        """Fetch planned/known deliveries from order fulfillments.

        ``detailed`` also asks for the delivery message and the estimated
        arrival, for the delivery fast lane.
        """
        if detailed:
            data = await self._async_graphql(DELIVERY_DETAILS_OPERATION, DELIVERY_DETAILS_QUERY)
        else:
            data = await self._async_graphql(DELIVERIES_OPERATION, DELIVERIES_QUERY)
        return parse_deliveries(data)

    async def async_get_track_and_trace(self, order_id: int) -> TrackAndTrace | None:
        """Fetch the live track & trace (ETA window, message) of one order."""
        data = await self._async_graphql(TRACK_AND_TRACE_OPERATION, TRACK_AND_TRACE_QUERY, {"orderId": order_id})
        return parse_track_and_trace(data)

    async def async_get_stops_left(self, order_id: int) -> int | None:
        """Fetch how many customers the driver visits before this order."""
        data = await self._async_graphql(STOPS_LEFT_OPERATION, STOPS_LEFT_QUERY, {"orderId": order_id})
        return parse_stops_left(data)

    async def async_get_miles(self) -> int:
        """Fetch the Air Miles balance."""
        data = await self._async_graphql(MILES_OPERATION, MILES_QUERY)
        miles = data.get("milesBalance") or {}
        if miles.get("balance") is None:
            raise AhApiError(f"No miles balance in response (errorState={miles.get('errorState')})")
        return int(miles["balance"])

    async def async_get_premium_savings(self) -> float:
        """Fetch the total amount saved through the Premium subscription."""
        data = await self._async_graphql(PREMIUM_SAVINGS_OPERATION, PREMIUM_SAVINGS_QUERY)
        try:
            return _money_value(data["subscriptionPremiumSavingsV2"]["totalSavedAmount"])
        except (KeyError, TypeError, ValueError) as err:
            raise AhApiError(f"Unexpected premium savings response: {err!r}") from err

    async def async_get_settlements_total(self) -> float:
        """Fetch the total of open settlements (refunds owed)."""
        data = await self._async_graphql(SETTLEMENTS_OPERATION, SETTLEMENTS_QUERY)
        try:
            return _money_value(data["settlementsTotal"]["totalAmount"])
        except (KeyError, TypeError, ValueError) as err:
            raise AhApiError(f"Unexpected settlements response: {err!r}") from err

    async def async_get_saving_goal(self) -> SavingGoalInfo | None:
        """Fetch the koopzegels saving goal; None when no goal is set."""
        data = await self._async_graphql(SAVING_GOAL_OPERATION, SAVING_GOAL_QUERY)
        goal = data.get("purchaseStampSavingGoal")
        if not goal:
            return None
        try:
            return SavingGoalInfo(name=goal.get("name"), amount=_money_value(goal["amount"]))
        except (KeyError, TypeError, ValueError) as err:
            raise AhApiError(f"Unexpected saving goal response: {err!r}") from err

    async def async_get_basket(self) -> BasketInfo:
        """Fetch a summary of the current webshop basket."""
        data = await self._async_graphql(BASKET_OPERATION, BASKET_QUERY)
        try:
            summary = (data.get("basket") or {}).get("summary") or {}
            total = ((summary.get("price") or {}).get("totalPrice") or {}).get("amount")
            return BasketInfo(
                quantity=int(summary.get("quantity") or 0),
                total=float(total) if total is not None else 0.0,
            )
        except (TypeError, ValueError) as err:
            raise AhApiError(f"Unexpected basket response: {err!r}") from err

    async def async_get_list_items(self) -> list[AhListItem]:
        """Fetch the items on the shopping list ("Mijn lijst")."""
        data = await self._async_rest("GET", SHOPPINGLIST_ITEMS_URL)
        return parse_list_items(data)

    async def async_add_free_text_item(self, description: str, quantity: int = 1) -> Any:
        """Add a free-text (unlinked) item to the shopping list; returns the raw response.

        The API merges by description, so adding an existing item is a no-op.
        """
        # No productId makes it a free-text note; type and originCode are mandatory.
        item = AhListItem(description=description, checked=False, quantity=quantity)
        return await self._async_rest("PATCH", SHOPPINGLIST_ITEMS_URL, {"items": [_list_write_entry(item)]})

    async def async_set_item_checked(self, item: AhListItem, checked: bool) -> None:
        """Check or uncheck one shopping list item (a merge on the same PATCH)."""
        await self._async_rest("PATCH", SHOPPINGLIST_ITEMS_URL, {"items": [_list_write_entry(item, checked=checked)]})

    async def async_write_list_items(self, items: list[AhListItem]) -> None:
        """Write several items at once, each with the checked state it carries.

        Adding and checking are the same merge-by-description PATCH, so a whole
        sync run travels in one call (or a few, for a long list: see
        :data:`LIST_WRITE_BATCH_SIZE`) instead of one request per item.
        """
        for start in range(0, len(items), LIST_WRITE_BATCH_SIZE):
            batch = items[start : start + LIST_WRITE_BATCH_SIZE]
            payload = {"items": [_list_write_entry(item) for item in batch]}
            await self._async_rest("PATCH", SHOPPINGLIST_ITEMS_URL, payload)

    async def async_delete_list_items(self, items: list[AhListItem]) -> None:
        """Delete items from the shopping list: a merge with quantity 0 removes them."""
        payload = {"items": [_list_write_entry(item, quantity=0) for item in items]}
        await self._async_rest("PATCH", SHOPPINGLIST_ITEMS_URL, payload)

    def _store_tokens(self, data: dict[str, Any]) -> None:
        try:
            access_token = data["access_token"]
            expires_in = float(data["expires_in"])
        except (KeyError, TypeError, ValueError) as err:
            raise AhApiError(f"Unexpected token response: {err!r}") from err
        self._access_token = access_token
        self._expires_at = time.monotonic() + expires_in
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            if self._token_updated_callback is not None:
                self._token_updated_callback(new_refresh)

    async def _async_ensure_token(self) -> None:
        async with self._token_lock:
            if self._access_token is None or time.monotonic() >= self._expires_at - TOKEN_EXPIRY_MARGIN:
                _LOGGER.debug("Access token missing or near expiry, refreshing")
                await self.async_refresh()

    async def _async_token_request(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self._async_post(url, payload, DEFAULT_HEADERS)
        if response.status in (400, 401, 403):
            raise AhAuthError(f"Token request rejected with HTTP {response.status}")
        return await self._async_json(response)

    async def _async_graphql(
        self,
        operation: str,
        query: str,
        variables: dict[str, Any] | None = None,
        operation_type: str = "query",
    ) -> dict[str, Any]:
        await self._async_ensure_token()
        headers = {
            **DEFAULT_HEADERS,
            "Authorization": f"Bearer {self._access_token}",
            "x-apollo-operation-name": operation,
            "x-apollo-operation-type": operation_type,
        }
        payload = {"operationName": operation, "query": query, "variables": variables or {}}
        _LOGGER.debug("GraphQL request: %s", operation)
        response = await self._async_post(GRAPHQL_URL, payload, headers)
        if response.status in (401, 403):
            raise AhAuthError(f"GraphQL request {operation} rejected with HTTP {response.status}")
        body = await self._async_json(response)
        if body.get("errors"):
            raise AhApiError(f"GraphQL errors: {body['errors']}")
        data = body.get("data")
        if not isinstance(data, dict):
            raise AhApiError("GraphQL response contains no data")
        return data

    async def _async_rest(self, method: str, url: str, payload: dict[str, Any] | None = None) -> Any:
        """An authenticated REST call; returns the parsed JSON body (None when empty)."""
        await self._async_ensure_token()
        headers = {**DEFAULT_HEADERS, "Authorization": f"Bearer {self._access_token}"}
        _LOGGER.debug("REST request: %s %s", method, url)
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                response = await self._session.request(method, url, json=payload, headers=headers)
        except TimeoutError as err:
            raise AhApiError(f"Timeout talking to {url}") from err
        except aiohttp.ClientError as err:
            raise AhApiError(f"Error talking to {url}: {err!r}") from err
        if response.status in (401, 403):
            raise AhAuthError(f"{method} {url} rejected with HTTP {response.status}")
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                body = await response.read()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise AhApiError(f"Invalid response from {url}: {err!r}") from err
        if response.status >= 400:
            detail = f": {body.decode('utf-8', errors='replace')[:300]}" if body else ""
            raise AhApiError(f"HTTP {response.status} from {url}{detail}")
        # PATCH endpoints may answer 204/empty; only parse what is there.
        try:
            return json.loads(body) if body else None
        except ValueError as err:
            raise AhApiError(f"Invalid response from {url}: {err!r}") from err

    async def _async_post(self, url: str, payload: dict[str, Any], headers: dict[str, str]) -> aiohttp.ClientResponse:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                return await self._session.post(url, json=payload, headers=headers)
        except TimeoutError as err:
            raise AhApiError(f"Timeout talking to {url}") from err
        except aiohttp.ClientError as err:
            raise AhApiError(f"Error talking to {url}: {err!r}") from err

    async def _async_json(self, response: aiohttp.ClientResponse) -> Any:
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                body = await response.read()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise AhApiError(f"Invalid response from {response.url}: {err!r}") from err
        if response.status >= 400:
            # The AH GraphQL endpoint answers schema errors with HTTP 400; the
            # body names the offending field, so include it.
            detail = f": {body.decode('utf-8', errors='replace')[:300]}" if body else ""
            raise AhApiError(f"HTTP {response.status} from {response.url}{detail}")
        try:
            return json.loads(body)
        except ValueError as err:
            raise AhApiError(f"Invalid response from {response.url}: {err!r}") from err
