"""Pricing: pure functions. No database, no network, no clock.

    price_basket            merge duplicate lines, price each one
      price_line            availability, list price, offers, floor
        candidate_offers    which offers apply, and the near misses
        resolve_offers      best single non-stackable offer, then the stackable ones
        apply_floor         the net price never goes below the floor

Every step appends rule ids (see `rules`) in the order it ran, so the decision
trace records exactly why each price came out as it did.

Policies (agreed 29-30 Nov 2026):
- Offers are per line; `min_qty` counts pieces on that line.
- Percent offers are taken off the list price and add up (5% + 3% = 8%), never compounded.
- Flat offers are rupees off per piece.
- A product with no floor, or a floor above its list price, gets no offer at all.
- A quantity above stock is capped at stock, as order placement does.
- A product past its due date is never priced (decided 4 Dec 2026).
"""
from collections.abc import Sequence
from decimal import Decimal

from app.engine import rules
from app.engine.money import ZERO, percent_of, to_money
from app.engine.ports import PKT
from app.engine.rules import LineSkip, OfferSkip, Pick
from app.engine.types import (BasketPricing, EngineFacts, LineInput, NearMiss, OfferApplication, OfferFacts,
                              PricedLine, PricingContext, ProductFacts, SkippedLine)


def is_expired(product: ProductFacts, ctx: PricingContext) -> bool:
    """Past its due date on today's date in Pakistan: never quoted, offered or suggested."""
    return product.expiry_date is not None and product.expiry_date < ctx.now.astimezone(PKT).date()


def offer_targets(offer: OfferFacts, product: ProductFacts) -> bool:
    """Product offer, else category offer, else an offer on everything."""
    if offer.product_id is not None:
        return offer.product_id == product.id
    if offer.category is not None:
        return offer.category == product.category
    return True


def offer_skip_reason(offer: OfferFacts, product: ProductFacts, qty: int, ctx: PricingContext) -> OfferSkip | None:
    """None if the offer applies to this line, else the first reason it does not.

    The store already filters inactive, out-of-window and other-segment offers in
    SQL; they are checked again here so a stale or cached offer list can never
    apply an offer that has ended.
    """
    if not offer_targets(offer, product):
        return OfferSkip.NOT_TARGETED
    if not offer.active:
        return OfferSkip.INACTIVE
    if offer.starts_at > ctx.now:
        return OfferSkip.NOT_STARTED
    if offer.ends_at is not None and offer.ends_at <= ctx.now:
        return OfferSkip.EXPIRED
    if offer.segment is not None and offer.segment != ctx.segment:
        return OfferSkip.SEGMENT
    if qty < offer.min_qty:
        return OfferSkip.MIN_QTY
    return None


def candidate_offers(product: ProductFacts, qty: int, offers: Sequence[OfferFacts], ctx: PricingContext
                     ) -> tuple[tuple[OfferFacts, ...], tuple[tuple[OfferFacts, OfferSkip], ...]]:
    """(offers that apply, near misses). A near miss targets this product or its
    category but failed another check; offers for other products are dropped silently."""
    matched: list[OfferFacts] = []
    near: list[tuple[OfferFacts, OfferSkip]] = []
    for offer in offers:
        reason = offer_skip_reason(offer, product, qty, ctx)
        if reason is None:
            matched.append(offer)
        elif reason is not OfferSkip.NOT_TARGETED:
            near.append((offer, reason))
    return tuple(matched), tuple(near)


def saving_per_piece(offer: OfferFacts, list_price: Decimal) -> Decimal:
    """Rupees this offer takes off one piece on its own, never more than the list price."""
    if offer.discount_type == "percent":
        saving = percent_of(list_price, offer.discount_value)
    else:
        saving = to_money(offer.discount_value)
    return min(saving, list_price)


def resolve_offers(candidates: Sequence[OfferFacts], list_price: Decimal) -> tuple[tuple[OfferFacts, Pick], ...]:
    """The single non-stackable offer that saves the most (lowest id on a tie),
    then every stackable offer, in id order."""
    singles = sorted((o for o in candidates if not o.stackable),
                     key=lambda o: (-saving_per_piece(o, list_price), o.id))
    stacked = sorted((o for o in candidates if o.stackable), key=lambda o: o.id)
    chosen: list[tuple[OfferFacts, Pick]] = [(singles[0], Pick.BEST_SINGLE)] if singles else []
    chosen.extend((o, Pick.STACKED) for o in stacked)
    return tuple(chosen)


def apply_floor(list_price: Decimal, discount: Decimal, floor: Decimal) -> tuple[Decimal, bool]:
    """(net price per piece, whether the floor cut the discount)."""
    net = list_price - min(discount, list_price)
    if net < floor:
        return floor, True
    return net, False


def price_line(product: ProductFacts, qty: int, offers: Sequence[OfferFacts], ctx: PricingContext
               ) -> tuple[PricedLine | SkippedLine, list[str]]:
    """Price one product. Returns the line (or why it was skipped) and the rules fired."""
    if not product.active:
        return SkippedLine(product.id, qty, LineSkip.INACTIVE), [rules.line_skipped(product.id, LineSkip.INACTIVE)]
    if is_expired(product, ctx):
        return SkippedLine(product.id, qty, LineSkip.EXPIRED), [rules.line_skipped(product.id, LineSkip.EXPIRED)]
    if product.stock <= 0:
        return (SkippedLine(product.id, qty, LineSkip.OUT_OF_STOCK),
                [rules.line_skipped(product.id, LineSkip.OUT_OF_STOCK)])

    fired: list[str] = []
    if qty > product.stock:
        fired.append(rules.stock_capped(product.id, product.stock))
        qty = product.stock
    fired.append(rules.list_price(product.id))

    list_price = product.list_price
    if product.floor is None:
        fired.append(rules.floor_missing(product.id))
        return PricedLine(product, qty, list_price), fired
    if product.floor > list_price:
        fired.append(rules.floor_invalid(product.id))
        return PricedLine(product, qty, list_price), fired

    matched, near = candidate_offers(product, qty, offers, ctx)
    fired.extend(rules.offer_skip(o.id, reason) for o, reason in near)
    fired.extend(rules.offer_match(o.id) for o in matched)
    headroom = list_price - product.floor  # the most any discount can take off one piece
    near_misses = tuple(NearMiss(o.id, o.name, reason, o.min_qty, min(saving_per_piece(o, list_price), headroom))
                        for o, reason in near)
    chosen = resolve_offers(matched, list_price)
    if not chosen:
        return PricedLine(product, qty, list_price, near_misses=near_misses), fired
    fired.extend(rules.offer_pick(o.id, how) for o, how in chosen)

    wanted = [(o, saving_per_piece(o, list_price)) for o, _ in chosen]
    net, clamped = apply_floor(list_price, sum((s for _, s in wanted), ZERO), product.floor)

    # Hand the discount actually given out to the offers in the order they were chosen,
    # so each AppliedOffer reports what it really took off.
    remaining = list_price - net
    applied: list[OfferApplication] = []
    for offer, saving in wanted:
        given = min(saving, remaining)
        remaining -= given
        if given > 0:
            applied.append(OfferApplication(offer.id, offer.name, given, qty, offer.min_qty, offer.segment))
        else:
            fired.append(rules.offer_dropped(offer.id))
    fired.append(rules.floor_clamped(product.id) if clamped else rules.floor_ok(product.id))
    return PricedLine(product, qty, net, tuple(applied), clamped, near_misses), fired


def offer_beneficiaries(offer: OfferFacts, products: Sequence[ProductFacts], ctx: PricingContext
                        ) -> tuple[ProductFacts, ...]:
    """The products on which this offer would really take money off if the retailer
    bought `min_qty` of them now. Uses `price_line` itself, so an offer the dashboard
    shows is exactly an offer the engine applies: no floor, a floor at the list price,
    or stock below `min_qty` all mean the product does not count."""
    result = []
    for product in products:
        if not offer_targets(offer, product):
            continue
        line, _ = price_line(product, offer.min_qty, [offer], ctx)
        if isinstance(line, PricedLine) and line.offers:
            result.append(product)
    return tuple(result)


def price_basket(items: Sequence[LineInput], facts: EngineFacts, ctx: PricingContext) -> BasketPricing:
    """Price every requested product. The same product twice becomes one line."""
    merged: dict[int, int] = {}
    for item in items:
        merged[item.product_id] = merged.get(item.product_id, 0) + item.qty

    lines: list[PricedLine] = []
    skipped: list[SkippedLine] = []
    fired: list[str] = []
    for product_id, qty in merged.items():
        product = facts.products.get(product_id)
        if product is None:
            skipped.append(SkippedLine(product_id, qty, LineSkip.UNKNOWN))
            fired.append(rules.line_skipped(product_id, LineSkip.UNKNOWN))
            continue
        result, line_rules = price_line(product, qty, facts.offers, ctx)
        fired.extend(line_rules)
        if isinstance(result, PricedLine):
            lines.append(result)
        else:
            skipped.append(result)
    return BasketPricing(tuple(lines), tuple(skipped), tuple(fired))
