"""P2-T6 session pinning and exploration tests."""

from __future__ import annotations

from fakeredis import aioredis

from governor.catalog import DeclaredCapabilities, UpstreamModel
from governor.config import GovernorConfig
from governor.router.features import extract
from governor.router.select import RedisPinStore, select_route


def chat_model(model_id: str, prior_family: str = "free") -> UpstreamModel:
    return UpstreamModel(
        id=model_id,
        cls="chat",
        tier="free",
        provider=model_id.split("/", 1)[0],
        family=prior_family,
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )


def test_pinned_candidate_is_primary(
    cfg: GovernorConfig,
) -> None:
    pinned = chat_model("ps/pinned")
    top = chat_model("ps/top")
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix"}]}, {})

    route = select_route(
        [top, pinned],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.70, "*pinned*": 0.50},
        pinned_model="ps/pinned",
        observation_counts={"ps/pinned": 100, "ps/top": 100},
        exploration_draw=0.99,
        now=100,
    )

    assert route.primary == "ps/pinned"
    assert route.reason == "pinned"


def test_ineligible_pin_falls_back_to_static_ranking(
    cfg: GovernorConfig,
) -> None:
    paid = UpstreamModel(
        id="cl/paid",
        cls="chat",
        tier="paid",
        provider="cl",
        family="paid",
        capabilities=DeclaredCapabilities(tools=True),
        context_length=128000,
    )
    free = chat_model("ps/free")
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix"}]}, {})

    route = select_route(
        [paid, free],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.70},
        pinned_model="cl/paid",
        now=100,
    )

    assert route.primary == "ps/free"


def test_explore_promising_unobserved_model_when_draw_is_low(
    cfg: GovernorConfig,
) -> None:
    established = chat_model("ps/established")
    newcomer = chat_model("ps/newcomer")
    features = extract("coder", {"messages": [{"role": "user", "content": "Fix"}]}, {})

    route = select_route(
        [established, newcomer],
        cfg.profiles["coder"],
        features,
        priors={"*": 0.70, "*newcomer*": 0.65},
        observation_counts={"ps/established": 100, "ps/newcomer": 5},
        exploration_draw=0.01,
        exploration_rate=0.05,
        now=100,
    )

    assert route.primary == "ps/newcomer"
    assert route.reason == "explore"


def test_coder_high_never_explores(
    cfg: GovernorConfig,
) -> None:
    established = chat_model("ps/established")
    newcomer = chat_model("ps/newcomer")
    features = extract(
        "coder-high",
        {"messages": [{"role": "user", "content": "Solve a hard task"}]},
        {},
    )

    route = select_route(
        [established, newcomer],
        cfg.profiles["coder-high"],
        features,
        priors={"*": 0.70, "*newcomer*": 0.65},
        observation_counts={"ps/established": 100, "ps/newcomer": 5},
        exploration_draw=0.01,
        exploration_rate=0.05,
        now=100,
    )

    assert route.primary != "ps/newcomer"


async def test_redis_pin_store_round_trip_and_ttl() -> None:
    redis = aioredis.FakeRedis(decode_responses=True)
    store = RedisPinStore(redis=redis, prefix="gov", ttl_s=7200)

    await store.set("session-1", "ps/pinned")
    assert await store.get("session-1") == "ps/pinned"
    assert await redis.ttl("gov:pin:session-1") > 0

    await redis.aclose()
