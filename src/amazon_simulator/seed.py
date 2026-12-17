"""Deterministic, original product and market observations for the simulator."""

from dataclasses import dataclass
from datetime import date, timedelta

from .models import AmazonMarket
from .seed_locales import LOCAL_COPY


@dataclass(frozen=True)
class Watch:
    brand: str
    model: str
    german_name: str
    english_name: str
    german_color: str
    english_color: str
    case: str
    strap: str
    movement: str
    diameter: float
    thickness: float
    strap_width: float
    resistance: float
    weight: float
    origin: str
    warranty: int


WATCHES = (
    Watch("Veylune", "Arc R33", "Rechteckige Damen-Quarzuhr", "Women's rectangular quartz watch",
          "Salbeigrün", "Sage green", "steel", "silicone", "quartz", 33, 9.4, 14, 3, 35.8, "CN", 24),
    Watch("Orvellen", "Metro L28", "Kleine Damenuhr mit Lederarmband", "Women's small leather-strap watch",
          "Kastanienbraun", "Chestnut brown", "steel", "leather", "quartz", 28, 7.1, 12, 3, 26.5, "CN", 24),
    Watch("Merevane", "Linea S30", "Analoge Damenuhr mit Milanaiseband", "Women's analog mesh bracelet watch",
          "Silber", "Silver", "steel", "mesh", "quartz", 30, 7.8, 14, 5, 51.2, "MY", 24),
    Watch("Brinwyke", "Trail D34", "Digitale Damen-Sportuhr", "Women's digital sports watch",
          "Anthrazit", "Charcoal", "resin", "silicone", "digital", 34, 11.3, 16, 10, 38.4, "CN", 24),
    Watch("Tidemere", "Loom N32", "Runde Damen-Quarzuhr mit Textilband", "Women's round nylon-strap quartz watch",
          "Nachtblau", "Navy", "steel", "nylon", "quartz", 32, 8.2, 16, 5, 31.6, "JP", 24),
    Watch("Elnovar", "Iris G24", "Ovale Damen-Schmuckuhr", "Women's oval bracelet watch",
          "Roségoldfarben", "Rose gold tone", "steel", "steel", "quartz", 24, 6.8, 10, 3, 42.3, "CN", 24),
    Watch("Veylune", "Hour A36", "Damen-Automatikuhr mit Edelstahlband", "Women's automatic stainless steel watch",
          "Bicolor Silber und Gold", "Two-tone silver and gold", "steel", "steel", "automatic",
          36, 12.1, 18, 5, 88.7, "MY", 24),
    Watch("Orvellen", "Studio M32", "Mechanische Damenuhr mit Handaufzug", "Women's hand-wound mechanical watch",
          "Dunkelgrau", "Slate grey", "steel", "leather", "mechanical", 32, 9.6, 15, 3, 36.1, "JP", 24),
)

# Prices are expressed in whole currency units before retail rounding.
LIST_PRICES = {
    "DE": (60, 62, 76, 55, 65, 80, 164, 139),
    "UK": (52, 55, 68, 49, 59, 72, 149, 125),
    "US": (59, 63, 77, 56, 66, 82, 169, 145),
    "FR": (64, 63, 79, 57, 69, 83, 169, 145),
    "IT": (62, 59, 75, 53, 65, 82, 158, 132),
    "ES": (59, 55, 72, 50, 62, 75, 152, 130),
    "CN": (339, 319, 429, 279, 349, 459, 969, 779),
}
CATALOG = {
    "DE": ("90010001001", "Fashion > Damen > Uhren > Armbanduhren"),
    "UK": ("90010002001", "Fashion > Women > Watches > Wrist Watches"),
    "US": ("90010003001", "Clothing, Shoes & Jewelry > Women > Watches > Wrist Watches"),
    "FR": ("90010004001", "Mode > Femme > Montres > Montres-bracelets"),
    "IT": ("90010005001", "Moda > Donna > Orologi > Orologi da polso"),
    "ES": ("90010006001", "Moda > Mujer > Relojes > Relojes de pulsera"),
    "CN": ("90010007001", "钟表 > 腕表 > 女士腕表"),
}
EAN_PREFIXES = {"DE": "209610", "UK": "209620", "FR": "209630", "IT": "209640", "ES": "209650", "CN": "209660"}
SHIPPING_PRICES = {"DE": 3.99, "UK": 2.95, "US": 4.49, "FR": 3.90, "IT": 4.50, "ES": 3.49, "CN": 8.0}
SELLER_SUFFIXES = {"DE": "Handel", "FR": "Boutique", "IT": "Store Italia", "ES": "Tienda", "CN": "腕表店"}
VOLUME_FACTORS = {"DE": 1.0, "UK": 0.84, "US": 1.68, "FR": 0.89, "IT": 0.68, "ES": 0.61, "CN": 2.42}
CPC_FACTORS = {"FR": 0.95, "IT": 0.84, "ES": 0.82, "CN": 4.5}
MATERIALS = {
    "steel": ("Edelstahl", "stainless steel"),
    "resin": ("Kunstharz", "resin"),
    "silicone": ("Silikon", "silicone"),
    "leather": ("Leder", "leather"),
    "mesh": ("Edelstahl-Milanaise", "stainless steel mesh"),
    "nylon": ("Nylon", "nylon"),
}
MOVEMENTS = {
    "quartz": ("Quarz", "quartz"),
    "digital": ("Digital", "digital"),
    "automatic": ("Automatik", "automatic"),
    "mechanical": ("Handaufzug", "hand-wound mechanical"),
}
DATES = ("2026-08-16", "2026-09-13", "2026-10-11", "2026-11-22", "2026-12-06")


def _asin(marketplace: str, number: int) -> str:
    return f"Z0S{marketplace}{number:05d}"


def _external_id(marketplace: str, number: int) -> tuple[str, str]:
    # Restricted-circulation prefixes and valid check digits for local fixtures.
    # These are example codes and are not identifiers supplied by GS1 to a seller.
    if marketplace == "US":
        kind, digits = "UPC", f"4008700{number:04d}"
    else:
        kind, digits = "EAN", f"{EAN_PREFIXES[marketplace]}{number:06d}"
    total = sum(int(digit) * (3 if index % 2 == 0 else 1) for index, digit in enumerate(reversed(digits)))
    return kind, digits + str(-total % 10)


def _snapshots(marketplace: str, watch: Watch, number: int) -> list[dict]:
    retail = LIST_PRICES[marketplace][number - 1]
    local_china = marketplace == "CN"
    price_tail = 0.0 if local_china else 0.99
    seller_suffix = SELLER_SUFFIXES.get(marketplace, "Direct")
    initial_ratings = (4.3, 4.4, 4.2, 3.9, 4.5, 4.1, 4.5, 4.3)
    snapshots = []
    for index, captured_at in enumerate(DATES):
        reduction = (4, 6, 5, 13, 8)[index] + number % 3
        if local_china:
            reduction *= 10
        stock = 0 if number in {4, 7} and index == 3 else 27 + (number * 17 + index * 31) % 112
        fulfillment = "FBM" if local_china or (number + index) % 4 == 0 else "FBA"
        condition = "used_like_new" if number == 8 and index == 1 else "new"
        snapshots.append({
            "captured_at": captured_at,
            "price": retail - reduction + price_tail,
            "list_price": retail + price_tail,
            "shipping_price": 0.0 if fulfillment == "FBA" else SHIPPING_PRICES[marketplace],
            "stock": stock,
            "condition": condition,
            "fulfillment_channel": fulfillment,
            "seller_name": f"{watch.brand} {seller_suffix}",
            "featured_offer": stock > 0 and condition == "new" and (number + index) % 5 != 0,
            "sales_rank": 180 + number * 94 + (43, 16, 30, -65, -17)[index] + number % 3 * index * 7,
            "rating": round(initial_ratings[number - 1] + (0, -0.1, 0.1, 0, 0.1)[index], 1),
            "review_count": 32 + number * 23 + index * (8 + number % 5),
        })
    return snapshots


def _product(marketplace: str, watch: Watch, number: int) -> dict:
    german = marketplace == "DE"
    case = MATERIALS[watch.case][0 if german else 1]
    strap = MATERIALS[watch.strap][0 if german else 1]
    movement = MOVEMENTS[watch.movement][0 if german else 1]
    local = LOCAL_COPY.get(marketplace)
    if german:
        color = watch.german_color
        title = f"{watch.brand} {watch.model} {watch.german_name}, {watch.diameter:g} mm, {color}"
        bullets = [
            f"Uhrwerk: {movement}",
            f"Gehäuse aus {case}; Durchmesser {watch.diameter:g} mm, Höhe {watch.thickness:g} mm",
            f"Armband: {strap}, {watch.strap_width:g} mm breit, Farbe {color}",
            f"Wasserdichtigkeit: {watch.resistance:g} ATM gemäß hinterlegter Produktspezifikation",
            "Lieferumfang: Armbanduhr, Aufbewahrungsbox und Kurzanleitung",
        ]
        description = (f"{watch.model} ist eine Damenuhr von {watch.brand} mit einem Gehäuse aus {case} "
                       f"und einem Armband aus {strap}. Das Modell in {color} wird in einer separaten Box "
                       "geliefert. Maße und Hinweise zur Benutzung stehen in der Produktbeschreibung und Beilage.")
    elif local:
        name, color = local.product_labels[number - 1]
        case, strap = local.materials[watch.case], local.materials[watch.strap]
        values = {"brand": watch.brand, "model": watch.model, "case": case, "strap": strap,
                  "color": color.lower(), "movement": local.movements[watch.movement]}
        for key, number_value in (("diameter", watch.diameter), ("thickness", watch.thickness),
                                  ("width", watch.strap_width), ("resistance", watch.resistance)):
            formatted = f"{number_value:g}"
            values[key] = formatted if marketplace == "CN" else formatted.replace(".", ",")
        unit = "毫米" if marketplace == "CN" else "mm"
        title = f"{watch.brand} {watch.model} {name} · {values['diameter']} {unit} · {color}"
        bullets = [template.format(**values) for template in local.bullets]
        description = local.description.format(**values)
    else:
        color = watch.english_color.replace("grey", "gray") if marketplace == "US" else watch.english_color
        name = watch.english_name.replace("analog", "analogue") if marketplace == "UK" else watch.english_name
        title = f"{watch.brand} {watch.model} {name}, {watch.diameter:g} mm, {color}"
        bullets = [
            f"Movement: {movement}",
            f"{case.capitalize()} case, {watch.diameter:g} mm diameter and {watch.thickness:g} mm thick",
            f"{strap.capitalize()} strap, {watch.strap_width:g} mm wide, supplied in {color.lower()}",
            f"Water resistance rating: {watch.resistance:g} ATM according to the product specification",
            "Includes wristwatch, storage box and quick-start guide",
        ]
        description = (f"The {watch.brand} {watch.model} pairs a {case} case with a {strap} strap. "
                       f"The {color.lower()} finish is supplied in a separate storage box with a quick-start guide. "
                       "Check the case and strap dimensions before choosing a size.")
    browse_node, category_path = CATALOG[marketplace]
    external_id_type, external_id = _external_id(marketplace, number)
    return {
        "asin": _asin(marketplace, number),
        "sku": f"SIM-{marketplace}-{watch.model.upper().replace(' ', '-')}",
        "title": title,
        "brand": watch.brand,
        "manufacturer": f"{watch.brand} Timeworks",
        "model_number": watch.model.replace(" ", "-"),
        "browse_node": browse_node,
        "category_path": category_path,
        "bullet_points": bullets,
        "description": description,
        "country_of_origin": watch.origin,
        "color": color,
        "case_material": case,
        "strap_material": strap,
        "strap_color": color,
        "movement": watch.movement,
        "display_type": "digital" if watch.movement == "digital" else "analog",
        "case_diameter_mm": watch.diameter,
        "case_thickness_mm": watch.thickness,
        "strap_width_mm": watch.strap_width,
        "water_resistance_atm": watch.resistance,
        "weight_g": watch.weight,
        "package_length_mm": 102 + number * 3,
        "package_width_mm": 82 + number * 2,
        "package_height_mm": 43 + number,
        "package_weight_g": round(watch.weight + 60 + number * 4.5, 1),
        "warranty_months": watch.warranty,
        "external_id_type": external_id_type,
        "external_id": external_id,
        "snapshots": _snapshots(marketplace, watch, number),
    }


# Rating, review title, and sample text by locale. Use several plausible
# observations for each topic and rotate them across listings consistently.
REVIEWS = (
    (5, "Passt zum Büroalltag", "Trage die Uhr seit zwei Wochen ins Büro. Sie bleibt nicht an der Manschette hängen.",
     "Works for the office", "I have worn it to work for two weeks and it doesn't catch on my shirt cuff."),
    (4, "Schließe braucht etwas Übung", "Die Schließe war am Anfang schwergängig. Nach ein paar Tagen kam ich gut damit zurecht.",
     "Clasp takes some practice", "The clasp felt stiff at first. A few days in, it was much easier to fasten."),
    (2, "Für mein Handgelenk zu eng", "Die letzte Position am Armband war mir noch zu eng. Für ein schmaleres Handgelenk passt sie wahrscheinlich besser.",
     "Too tight for my wrist", "Even the last position on the strap was tight on my wrist. It may suit a smaller wrist better."),
    (5, "Zeitanzeige gut zu sehen", "Ich kann die Uhrzeit im Tageslicht schnell ablesen. Auch eine Woche später ist mir keine Abweichung aufgefallen.",
     "Easy to read", "The time is easy to check in daylight. After a week I haven't noticed any change in accuracy."),
    (3, "Bei schwachem Licht schwierig", "Bei Tageslicht kann ich die Anzeige gut lesen. In einem dunklen Raum muss ich näher hinsehen.",
     "Hard to read in dim light", "The display is clear in daylight. In a dim room I have to look a little closer."),
    (1, "Schließe blieb nicht zu", "Die Schließe öffnete sich beim Anziehen des Mantels mehrmals. Ich habe die Uhr deshalb zurückgesendet.",
     "The clasp wouldn't stay closed", "The clasp came undone several times while putting my coat on, so I returned it."),
    (4, "Gut verpacktes Geschenk", "Die Schachtel kam unbeschädigt an. Eine ausführlichere Anleitung zum Einstellen hätte geholfen.",
     "Nicely packaged gift", "The box arrived intact. A little more detail in the guide would have helped when setting the time."),
    (5, "Angenehm leicht zu tragen", "Am Ende eines langen Tages ist das Armband noch bequem. Die Uhr verrutscht an meinem Handgelenk nicht.",
     "Comfortable all day", "The strap still feels comfortable at the end of a long day and it stays in place on my wrist."),
    (4, "Maße stimmen", "Ich habe vor dem Kauf den Durchmesser verglichen. Die Uhr sitzt entsprechend der angegebenen Maße.",
     "Dimensions match the page", "I checked the case diameter before ordering and the size is as I expected."),
    (2, "Kleine Spuren am Gehäuse", "Nach kurzer Zeit hatte das Gehäuse feine Kratzer. Die Uhrzeit ließ sich aber weiterhin gut ablesen.",
     "Case picked up marks", "The case had fine scratches after a short time, although the time was still easy to read."),
    (3, "Armband anfangs steif", "Das Armband fühlte sich in der ersten Woche steif an. Die Größe passte, aber die Uhr lag nicht ganz flach an.",
     "Stiff strap at first", "The strap was stiff for the first week. The size fit, but it didn't sit quite flat against my wrist."),
    (5, "Schlichtes Design", "Die Oberfläche wirkt im Tageslicht ruhiger als erwartet. Ich trage die Uhr gern zu schlichter Kleidung.",
     "Simple design", "The finish looks understated in daylight. It goes well with the plain clothes I wear most often."),
    (4, "Für kleine Handgelenke geeignet", "Die Anzeige ist an meinem schmalen Handgelenk gut proportioniert. Ich hätte mir mehr Spielraum am Armband gewünscht.",
     "Suitable for a smaller wrist", "The display looks well proportioned on my small wrist, though I'd like more room to adjust the strap."),
    (5, "Ordentliche Verarbeitung", "Die Ränder am Gehäuse sind glatt und das Armband liegt sauber an. Auch nach einigen Wochen sitzt alles fest.",
     "Tidy finish", "The case edges feel smooth and the strap sits neatly. Everything still feels secure after a few weeks."),
    (4, "Farbe bei Tageslicht stimmig", "Die Farbe am Armband sah direkt nach dem Auspacken dunkler aus. Vor dem Fenster entspricht sie besser der Produktbeschreibung.",
     "Looks right in daylight", "The strap looked darker out of the box. By the window it was much closer to the colour described."),
    (3, "Zu wenig Hinweise in der Anleitung", "Das erste Einstellen hat etwas gedauert, weil ein Schritt in der Anleitung nur als kleines Bild gezeigt wurde.",
     "Guide could be clearer", "Setting it the first time took longer because one step in the guide was only shown as a small picture."),
)


def _reviews(marketplace: str, products: list[dict]) -> list[dict]:
    reviews = []
    local = LOCAL_COPY.get(marketplace)
    reviewer_prefix = local.reviewer_prefix if local else "WatchNote"
    for number, product in enumerate(products, 1):
        for index in range(8):
            text_index = (number * 3 + index) % len(REVIEWS)
            rating, de_title, de_body, en_title, en_body = REVIEWS[text_index]
            if local:
                title, body = local.reviews[text_index]
            elif marketplace == "DE":
                title, body = de_title, de_body
            else:
                title = en_title
                body = en_body.replace("colour", "color") if marketplace == "US" else en_body
            published = date(2026, 8, 19) + timedelta(days=index * 13 + number * 2)
            vine = marketplace != "CN" and index == 1 and number in {3, 7}
            reviews.append({
                "asin": product["asin"],
                "review_title": title,
                "content": body,
                "rating": rating,
                "captured_at": published.isoformat(),
                "reviewer_alias": f"{reviewer_prefix}-{marketplace}-{number:02d}{index + 1:02d}",
                "verified_purchase": not vine and (number + index) % 7 != 0,
                "helpful_votes": (number * 5 + index * 3) % 18 if index < 4 else (number + index) % 5,
                "variant_label": product["strap_color"],
                "vine": vine,
            })
    return reviews


# Localised German, UK and US keywords with search intent, related listing and
# a reference monthly volume. Search and conversion metrics remain simulated.
SEARCHES = (
    ("damenuhr", "ladies watch", "women's watch", "category", None, 8300),
    ("armbanduhr damen", "ladies wrist watch", "women's wrist watch", "category", None, 6200),
    ("uhr damen analog", "ladies analogue watch", "women's analog watch", "category", None, 4400),
    ("quarz damenuhr", "ladies quartz watch", "women's quartz watch", "category", None, 3400),
    ("kleine damenuhr", "small ladies watch", "small women's watch", "category", 2, 2800),
    ("sportuhr damen", "ladies sports watch", "women's sports watch", "category", 4, 2600),
    ("damenuhr rechteckig", "rectangular ladies watch", "rectangular women's watch", "style", 1, 1550),
    ("damenuhr mit silikonarmband", "ladies watch silicone strap", "women's watch silicone band", "feature", 1, 1420),
    ("salbeigrüne damenuhr", "sage green ladies watch", "sage green women's watch", "style", 1, 290),
    ("damenuhr 33 mm", "ladies watch 33mm case", "women's watch 33mm case", "feature", 1, 230),
    ("damenuhr lederarmband braun", "ladies watch brown leather strap", "women's watch brown leather band", "feature", 2, 1300),
    ("kleine damenuhr 28 mm", "ladies small watch 28mm", "small women's watch 28mm", "feature", 2, 412),
    ("silberne damenuhr milanaise", "silver ladies mesh watch", "silver women's mesh watch", "style", 3, 930),
    ("damenuhr edelstahl milanaiseband", "ladies stainless steel mesh watch", "women's stainless steel mesh watch", "feature", 3, 770),
    ("digitale sportuhr damen", "ladies digital sports watch", "women's digital sports watch", "feature", 4, 1580),
    ("damenuhr digital 10 atm", "ladies digital watch 10 atm", "women's digital watch 10 atm", "feature", 4, 385),
    ("leichte damenuhr mit textilband", "lightweight ladies fabric strap watch", "lightweight women's fabric band watch", "feature", 5, 460),
    ("blaue damenuhr nylonarmband", "navy ladies watch nylon strap", "navy women's watch nylon band", "style", 5, 375),
    ("ovale damenuhr roségold", "rose gold oval ladies watch", "rose gold oval women's watch", "style", 6, 685),
    ("damenuhr als geschenk", "watch gift for her", "watch gift for women", "use_case", 6, 1410),
    ("kleine ovale damenuhr", "small oval ladies bracelet watch", "small oval women's bracelet watch", "style", 6, 370),
    ("damen automatikuhr edelstahl", "ladies stainless steel automatic watch", "women's stainless steel automatic watch", "feature", 7, 863),
    ("bicolor automatikuhr damen", "ladies two tone automatic watch", "women's two tone automatic watch", "style", 7, 364),
    ("handaufzug damenuhr", "ladies hand wound mechanical watch", "women's hand wound mechanical watch", "feature", 8, 573),
    ("damenuhr zum business outfit", "ladies watch for work", "women's watch for work", "use_case", 2, 627),
    ("vey lune arc damenuhr", "veylune arc watch", "veylune arc women's watch", "brand", 1, 120),
    ("orvellen studio uhr", "orvellen studio watch", "orvellen studio women's watch", "brand", 8, 112),
    ("damenuhr für schmales handgelenk", "ladies watch slim wrist", "women's watch for small wrists", "use_case", 2, 1030),
)


def _keywords(marketplace: str) -> list[dict]:
    local = LOCAL_COPY.get(marketplace)
    if local:
        terms = local.keywords
    else:
        locale_index = {"DE": 0, "UK": 1, "US": 2}[marketplace]
        terms = tuple(row[locale_index] for row in SEARCHES)
    volume_factor = VOLUME_FACTORS[marketplace]
    cpc_factor = CPC_FACTORS.get(marketplace, 1.0)
    by_volume = sorted(range(len(SEARCHES)), key=lambda index: -SEARCHES[index][5])
    ranks = {index: rank for rank, index in enumerate(by_volume, 1)}
    keywords = []
    for index, (term, row) in enumerate(zip(terms, SEARCHES, strict=True)):
        intent, number, base_volume = row[3:]
        metrics = []
        for month, captured_at in enumerate(DATES[1:]):
            seasonality = (0.93, 1.02, 1.22, 1.14)[month]
            volume = round(base_volume * volume_factor * seasonality)
            impressions = int(volume * (0.65 + index % 6 * 0.045))
            clicks = int(impressions * (0.105 + index % 5 * 0.021))
            cart_adds = int(clicks * (0.17 + index % 4 * 0.042))
            purchases = int(cart_adds * (0.35 + (index + month) % 4 * 0.09))
            metrics.append({
                "captured_at": captured_at,
                "search_volume": volume,
                "competition": round(min(0.94, 0.14 + base_volume / 10500 + month * 0.015 + index % 3 * 0.02), 2),
                "impressions": impressions,
                "clicks": clicks,
                "cart_adds": cart_adds,
                "purchases": purchases,
                "sponsored_cpc": round((0.21 + base_volume / 14500 + index % 3 * 0.05 + month * 0.03) * cpc_factor, 2),
                "search_frequency_rank": 3700 + ranks[index] * 163 + (52, 0, -71, -26)[month],
            })
        keywords.append({
            "keyword": term,
            "kind": "core" if index < 6 else "long_tail",
            "asin": _asin(marketplace, number) if number else None,
            "search_intent": intent,
            "metrics": metrics,
        })
    return keywords


def seed_dataset(marketplace: AmazonMarket) -> dict[str, list[dict]]:
    """Build a new copy of the full simulated fixture for one market."""
    products = [_product(marketplace, watch, number) for number, watch in enumerate(WATCHES, 1)]
    return {"products": products, "reviews": _reviews(marketplace, products), "keywords": _keywords(marketplace)}
