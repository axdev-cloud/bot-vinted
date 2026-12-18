#!/usr/bin/env python3
"""Bot Vinted : surveille les nouvelles annonces correspondant à tes critères
et te prévient (console, Discord, Telegram) dès qu'une annonce apparaît.

Usage :
    python vinted_bot.py                 # boucle de surveillance (config.yaml)
    python vinted_bot.py --once          # une seule recherche puis s'arrête
    python vinted_bot.py -c autre.yaml   # autre fichier de configuration
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

import requests
import yaml

log = logging.getLogger("vinted_bot")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

LOCALES = {
    "fr": "fr-FR", "be": "fr-BE", "lu": "fr-LU", "es": "es-ES", "it": "it-IT",
    "de": "de-DE", "at": "de-AT", "nl": "nl-NL", "pt": "pt-PT", "pl": "pl-PL",
    "uk": "en-GB", "com": "en-US", "ie": "en-IE",
}

# Couleurs proposées par Vinted (filtre « Couleur »), par identifiant.
VINTED_COLORS = {
    "noir": 1, "marron": 2, "gris": 3, "beige": 4, "rose": 5, "violet": 6,
    "rouge": 7, "jaune": 8, "bleu": 9, "vert": 10, "orange": 11, "blanc": 12,
    "argente": 13, "dore": 14, "multicolore": 15, "kaki": 16, "turquoise": 17,
    "creme": 20, "abricot": 21, "corail": 22, "bordeaux": 23, "rose_poudre": 24,
    "lilas": 25, "bleu_clair": 26, "marine": 27, "vert_fonce": 28, "moutarde": 29,
    "menthe": 30,
}

# Identifiants Vinted des états d'un article.
CONDITIONS = {
    "neuf_avec_etiquette": 6,
    "neuf_sans_etiquette": 1,
    "tres_bon_etat": 2,
    "bon_etat": 3,
    "satisfaisant": 4,
}

# Depuis septembre 2026, l'API (svc-catalogue) attend les filtres sous la forme
# attribute_ids[...] ; les anciens noms (brand_ids...) sont ignorés sans erreur.
URL_PARAM_RENAMES = {
    "catalog": "attribute_ids[catalog]",
    "catalog_ids": "attribute_ids[catalog]",
    "brand_ids": "attribute_ids[brand]",
    "size_ids": "attribute_ids[size]",
    "status_ids": "attribute_ids[status]",
    "color_ids": "attribute_ids[colour]",
    "colour_ids": "attribute_ids[colour]",
    "material_ids": "attribute_ids[material]",
}
URL_PARAMS_IGNORED = {"time", "search_id", "page", "disabled_personalization"}
STATUS_PARAM = "attribute_ids[status]"


# --------------------------------------------------------------------------
# Utilitaires texte
# --------------------------------------------------------------------------
def normalize(text: str | None) -> str:
    """Minuscules sans accents, pour comparer « Très bon état » et « tres bon etat »."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", str(text))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower().strip()
    # « Arc’teryx », « Arc'teryx » et « Arcteryx » doivent être considérés identiques.
    for apostrophe in ("'", "’", "‘", "`", "´"):
        text = text.replace(apostrophe, "")
    return text


def as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [v for v in value if v is not None and v != ""]
    return [value]


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
@dataclass
class Search:
    name: str
    search_text: str = ""
    vinted_url: str = ""
    price_min: float | None = None
    price_max: float | None = None
    brands: list[str] = field(default_factory=list)
    sizes: list[str] = field(default_factory=list)
    colors: list[str] = field(default_factory=list)
    # Coloris : l'annonce passe si sa couleur Vinted est dans vinted_colors
    # OU si son titre cite un des colorway_names.
    vinted_colors: list[str] = field(default_factory=list)
    colorway_names: list[str] = field(default_factory=list)
    conditions: list[str] = field(default_factory=list)
    must_include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    api_params: dict[str, str] = field(default_factory=dict)
    # Statistiques de la dernière recherche (pour le récapitulatif quotidien).
    last_total: int = field(default=0, repr=False)
    last_matching: int = field(default=0, repr=False)

    @classmethod
    def from_dict(cls, data: dict) -> "Search":
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"Clés inconnues dans une recherche : {sorted(unknown)}")
        s = cls(**data)
        for attr in (
            "brands", "sizes", "colors", "conditions", "must_include", "exclude",
            "vinted_colors", "colorway_names",
        ):
            setattr(s, attr, [str(v) for v in as_list(getattr(s, attr))])
        for c in s.conditions:
            if normalize(c).replace(" ", "_") not in CONDITIONS:
                raise ValueError(
                    f"État inconnu « {c} » (valeurs possibles : {', '.join(CONDITIONS)})"
                )
        for c in s.vinted_colors:
            if s._color_key(c) not in VINTED_COLORS:
                raise ValueError(
                    f"Couleur Vinted inconnue « {c} » "
                    f"(valeurs possibles : {', '.join(VINTED_COLORS)})"
                )
        return s

    @staticmethod
    def _color_key(name: str) -> str:
        return normalize(name).replace(" ", "_").replace("-", "_")

    @property
    def uses_colorways(self) -> bool:
        return bool(self.vinted_colors or self.colorway_names)

    def color_params(self, per_page: int = 96) -> dict[str, str]:
        """Paramètres de la recherche limitée aux couleurs Vinted choisies."""
        params = self.build_params(per_page)
        ids = [str(VINTED_COLORS[self._color_key(c)]) for c in self.vinted_colors]
        params["attribute_ids[colour]"] = ",".join(ids)
        return params

    def title_has_colorway(self, item: "Item") -> bool:
        blob = item.text_blob()
        return any(normalize(n) in blob for n in self.colorway_names)

    def build_params(self, per_page: int = 96) -> dict[str, str]:
        """Construit les paramètres de requête pour l'API catalog/items."""
        params: dict[str, str] = {}
        if self.vinted_url:
            params.update(params_from_vinted_url(self.vinted_url))
        if self.search_text:
            params["search_text"] = self.search_text
        if self.price_min is not None:
            params["price_from"] = str(self.price_min)
        if self.price_max is not None:
            params["price_to"] = str(self.price_max)
        if self.conditions and STATUS_PARAM not in params:
            ids = [CONDITIONS[normalize(c).replace(" ", "_")] for c in self.conditions]
            params[STATUS_PARAM] = ",".join(str(i) for i in ids)
        for k, v in self.api_params.items():
            k = URL_PARAM_RENAMES.get(k.removesuffix("[]"), k)
            params[k] = str(v)
        params["order"] = "newest_first"
        params["per_page"] = str(per_page)
        params["page"] = "1"
        return params


def params_from_vinted_url(url: str) -> dict[str, str]:
    """Convertit une URL de recherche copiée depuis le navigateur
    (ex. https://www.vinted.fr/catalog?search_text=veste&brand_ids[]=53&size_ids[]=208)
    en paramètres pour l'API (attribute_ids[brand]=53, attribute_ids[size]=208...)."""
    grouped: dict[str, list[str]] = {}
    for key, value in parse_qsl(urlparse(url).query, keep_blank_values=False):
        key = key.removesuffix("[]")
        key = URL_PARAM_RENAMES.get(key, key)
        if key in URL_PARAMS_IGNORED:
            continue
        grouped.setdefault(key, []).append(value)
    return {k: ",".join(v) for k, v in grouped.items()}


def domain_from_config(cfg: dict) -> str:
    domain = cfg.get("domain") or "www.vinted.fr"
    for s in cfg.get("searches", []):
        if s.get("vinted_url"):
            host = urlparse(s["vinted_url"]).netloc
            if host and not cfg.get("domain"):
                domain = host
                break
    return domain


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(
            f"Fichier de configuration introuvable : {path}\n"
            "Copie config.example.yaml en config.yaml puis remplis tes critères."
        )
    with path.open(encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    if not cfg.get("searches"):
        sys.exit("La configuration doit contenir au moins une recherche dans « searches ».")
    return cfg


# --------------------------------------------------------------------------
# Annonces
# --------------------------------------------------------------------------
@dataclass
class Item:
    id: int
    title: str
    price: float
    currency: str
    total_price: float | None
    brand: str
    size: str
    condition: str
    url: str
    photo: str
    seller: str
    raw: dict

    @classmethod
    def from_api(cls, d: dict, domain: str) -> "Item":
        price, currency = _parse_price(d.get("price"), d.get("currency"))
        total, _ = _parse_price(d.get("total_item_price"), currency)
        photo = d.get("photo") or (d.get("photos") or [{}])[0] or {}
        box = d.get("item_box") or {}

        # Nouvelle API : marque en « first_line », « taille · état » en « second_line ».
        brand = d.get("brand_title") or ""
        size = d.get("size_title") or ""
        condition = d.get("status") or ""
        second = [p.strip() for p in str(box.get("second_line") or "").split("·") if p.strip()]
        if not condition and second:
            condition = second[-1]
        if not size and len(second) >= 2:
            size = second[0]
        if not brand and box.get("first_line"):
            brand = str(box["first_line"])

        title = d.get("title") or ""
        if not title and box.get("accessibility_label"):
            title = str(box["accessibility_label"]).split(",")[0]

        url = d.get("url") or d.get("path") or f"/items/{d.get('id') or box.get('item_id')}"
        if url.startswith("/"):
            url = f"https://{domain}{url}"
        if price is None and total is not None:
            price = total
        return cls(
            id=int(d.get("id") or box["item_id"]),
            title=title or brand,
            price=price if price is not None else 0.0,
            currency=currency or "EUR",
            total_price=total,
            brand=brand,
            size=size,
            condition=condition,
            url=url,
            photo=photo.get("url") or photo.get("full_size_url") or "",
            seller=(d.get("user") or {}).get("login") or "",
            raw=d,
        )

    def text_blob(self) -> str:
        box = self.raw.get("item_box") or {}
        parts = [
            self.title,
            self.brand,
            self.raw.get("description") or "",
            str(box.get("accessibility_label") or ""),
        ]
        return normalize(" ".join(parts))

    def summary(self) -> str:
        total = f" ({self.total_price:.2f} {self.currency} avec frais)" if self.total_price else ""
        return (
            f"{self.title}\n"
            f"  Prix : {self.price:.2f} {self.currency}{total}\n"
            f"  Marque : {self.brand or '-'} | Taille : {self.size or '-'} | "
            f"État : {self.condition or '-'}\n"
            f"  {self.url}"
        )


def _parse_price(value: Any, currency: Any = None) -> tuple[float | None, str | None]:
    """Le prix est soit une chaîne/un nombre, soit {"amount": "12.0", "currency_code": "EUR"}."""
    if value is None:
        return None, currency if isinstance(currency, str) else None
    if isinstance(value, dict):
        amount = value.get("amount")
        cur = value.get("currency_code") or currency
        try:
            return float(amount), cur
        except (TypeError, ValueError):
            return None, cur
    try:
        return float(str(value).replace(",", ".")), currency if isinstance(currency, str) else None
    except ValueError:
        return None, None


def matches(item: Item, s: Search) -> tuple[bool, str]:
    """Filtrage local, en complément des filtres de l'API.
    Renvoie (accepté, raison du refus)."""
    if s.price_min is not None and item.price < s.price_min:
        return False, "prix trop bas"
    if s.price_max is not None and item.price > s.price_max:
        return False, "prix trop élevé"
    if s.brands:
        brand = normalize(item.brand)
        if brand:
            ok = any(normalize(b) == brand for b in s.brands)
        else:  # marque absente de la réponse : on la cherche dans le texte
            ok = any(normalize(b) in item.text_blob() for b in s.brands)
        if not ok:
            return False, f"marque {item.brand!r}"
    if s.sizes and item.size:  # taille absente : le filtre de l'API suffit
        size = normalize(item.size)
        # « M / 38 / 10 » -> {"m", "38", "10"} ; on accepte si une taille demandée y figure.
        tokens = {t.strip() for t in size.replace("|", "/").split("/")} | {size}
        if not any(normalize(x) in tokens for x in s.sizes):
            return False, f"taille {item.size!r}"
    if s.conditions:
        wanted = {normalize(c).replace("_", " ") for c in s.conditions}
        if item.condition and normalize(item.condition) not in wanted:
            return False, f"état {item.condition!r}"
    blob = item.text_blob()
    if s.colors:
        colors_text = normalize(
            " ".join(
                str(item.raw.get(k) or "") for k in ("colour", "color", "color1", "color2")
            )
        )
        haystack = blob + " " + colors_text
        if not any(normalize(c) in haystack for c in s.colors):
            return False, "couleur absente"
    for word in s.must_include:
        if normalize(word) not in blob:
            return False, f"mot requis absent : {word!r}"
    for word in s.exclude:
        if normalize(word) in blob:
            return False, f"mot exclu : {word!r}"
    return True, ""


# --------------------------------------------------------------------------
# Client Vinted
# --------------------------------------------------------------------------
class VintedClient:
    """Recherche anonyme sur Vinted.

    Depuis septembre 2026 : on charge la page d'accueil (www.) pour obtenir le
    cookie « access_token_web » et l'en-tête « X-Anon-Id », puis on interroge
    https://api.<domaine>/svc-catalogue/items."""

    def __init__(self, domain: str, timeout: float = 20.0):
        self.domain = domain if domain.startswith("www.") else "www." + domain
        self.site = f"https://{self.domain}"
        self.api = f"https://api.{self.domain.removeprefix('www.')}"
        self.locale = LOCALES.get(self.domain.rsplit(".", 1)[-1], "fr-FR")
        self.timeout = timeout
        self.http = requests.Session()
        self.token: str | None = None
        self.anon_id: str | None = None

    def refresh_session(self) -> None:
        """Visite la page d'accueil pour obtenir le jeton de session anonyme."""
        self.http.cookies.clear()
        r = self.http.get(
            self.site + "/",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": f"{self.locale},en;q=0.5",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "none",
                "Upgrade-Insecure-Requests": "1",
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        self.token = r.cookies.get("access_token_web") or self.http.cookies.get(
            "access_token_web"
        )
        self.anon_id = (r.headers.get("X-Anon-Id") or "").strip() or None
        if not self.token:
            raise RuntimeError(
                f"Vinted n'a pas fourni de jeton de session (HTTP {r.status_code}). "
                "Le site bloque peut-être les robots."
            )
        log.debug("Session obtenue (anon_id=%s)", bool(self.anon_id))

    def _api_headers(self) -> dict[str, str]:
        h = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": f"{self.locale},en;q=0.5",
            "Origin": self.site,
            "Referer": self.site + "/",
            "Locale": self.locale,
            "Platform": "web",
            "X-Next-App": "marketplace-web",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
            "Cookie": f"access_token_web={self.token}",
        }
        if self.anon_id:
            h["X-Anon-Id"] = self.anon_id
        return h

    def search(self, params: dict[str, str]) -> list[dict]:
        if not self.token:
            self.refresh_session()
        url = self.api + "/svc-catalogue/items"
        params = dict(params)
        status = None
        for attempt in range(4):
            try:
                r = requests.get(
                    url, params=params, headers=self._api_headers(), timeout=self.timeout
                )
            except requests.RequestException as e:
                status = type(e).__name__
                log.warning("Vinted injoignable (%s), nouvel essai…", status)
                time.sleep(5 * (attempt + 1))
                continue
            status = r.status_code
            if status >= 500:
                log.warning("Vinted en difficulté (HTTP %s), nouvel essai…", status)
                time.sleep(5 * (attempt + 1))
                continue
            if status in (401, 403):
                log.info("Session refusée (%s), renouvellement…", status)
                time.sleep(2 + attempt * 3)
                self.refresh_session()
                continue
            if status == 429:
                wait = 30 * (attempt + 1)
                log.warning("Trop de requêtes (429), pause de %ss…", wait)
                time.sleep(wait)
                continue
            if status == 400 and "order" in params:
                log.warning("Requête refusée (400) : %s — nouvel essai sans tri.", r.text[:300])
                params.pop("order")
                continue
            if not r.ok:
                raise RuntimeError(
                    f"Vinted a répondu HTTP {status} sur {url} : {r.text[:300]!r}"
                )
            data = r.json()
            items = data.get("items")
            if items is None:
                raise RuntimeError(
                    f"Réponse inattendue de Vinted (clés : {sorted(data)[:15]})"
                )
            return items
        raise RuntimeError(f"Échec de la recherche après plusieurs essais (HTTP {status})")


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------
TELEGRAM_HINTS = {
    "unauthorized": "le token TELEGRAM_BOT_TOKEN est incorrect (recopie-le depuis @BotFather)",
    "chat not found": "le TELEGRAM_CHAT_ID est incorrect, ou tu n'as pas appuyé sur Démarrer dans ton bot",
    "bot can't initiate": "ouvre ton bot dans Telegram et appuie sur Démarrer",
    "bot was blocked": "tu as bloqué le bot dans Telegram : débloque-le",
}


def telegram_call(token: str, method: str, data: dict) -> None:
    """Appelle l'API Telegram et lève une erreur lisible (sans jamais afficher le token)."""
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/{method}", data=data, timeout=15)
    except requests.RequestException as e:
        raise RuntimeError(f"Telegram injoignable : {type(e).__name__}") from None
    if r.ok:
        return
    try:
        desc = r.json().get("description", "")
    except ValueError:
        desc = r.text[:200]
    hint = next((h for k, h in TELEGRAM_HINTS.items() if k in desc.lower()), "")
    if r.status_code == 404:
        hint = (
            "le token TELEGRAM_BOT_TOKEN est mal formé. Il doit ressembler à "
            "123456789:AAH... (des chiffres, deux-points, puis environ 35 caractères)"
        )
    raise RuntimeError(
        f"Telegram a refusé ({r.status_code}) : {desc}" + (f" → {hint}" if hint else "")
    )


class Notifier:
    def __init__(self, cfg: dict):
        # Les variables d'environnement (secrets GitHub) passent avant le fichier.
        tg = cfg.get("telegram") or {}
        self.discord = os.environ.get("DISCORD_WEBHOOK_URL") or (
            cfg.get("discord") or {}
        ).get("webhook_url")
        token = (os.environ.get("TELEGRAM_BOT_TOKEN") or tg.get("bot_token") or "").strip()
        if token.lower().startswith("bot") and ":" in token:
            token = token[3:]  # « bot123:ABC » collé par erreur
        self.tg_token = "".join(token.split())  # retire espaces et retours à la ligne
        self.tg_chat = "".join(
            str(os.environ.get("TELEGRAM_CHAT_ID") or tg.get("chat_id") or "").split()
        )

    @property
    def configured(self) -> bool:
        return bool(self.discord or (self.tg_token and self.tg_chat))

    def send_text(self, text: str) -> None:
        print(text, flush=True)
        if self.discord:
            requests.post(self.discord, json={"content": text}, timeout=15).raise_for_status()
        if self.tg_token and self.tg_chat:
            telegram_call(self.tg_token, "sendMessage", {"chat_id": self.tg_chat, "text": text})

    def send(self, search: Search, item: Item) -> None:
        print(f"\n🧥 [{search.name}] Nouvelle annonce !\n{item.summary()}\n", flush=True)
        if self.discord:
            self._safe(self._discord, search, item)
        if self.tg_token and self.tg_chat:
            self._safe(self._telegram, search, item)

    @staticmethod
    def _safe(fn, *args) -> None:
        try:
            fn(*args)
        except (requests.RequestException, RuntimeError) as e:
            log.warning("Notification échouée (%s) : %s", fn.__name__, e)

    def _discord(self, search: Search, item: Item) -> None:
        embed = {
            "title": item.title[:250],
            "url": item.url,
            "description": f"Recherche : **{search.name}**",
            "fields": [
                {"name": "Prix", "value": f"{item.price:.2f} {item.currency}", "inline": True},
                {"name": "Taille", "value": item.size or "-", "inline": True},
                {"name": "Marque", "value": item.brand or "-", "inline": True},
                {"name": "État", "value": item.condition or "-", "inline": True},
            ],
        }
        if item.photo:
            embed["image"] = {"url": item.photo}
        requests.post(self.discord, json={"embeds": [embed]}, timeout=15).raise_for_status()

    def _telegram(self, search: Search, item: Item) -> None:
        text = f"🧥 [{search.name}] Nouvelle annonce !\n{item.summary()}"
        if item.photo:
            try:
                telegram_call(
                    self.tg_token,
                    "sendPhoto",
                    {"chat_id": self.tg_chat, "photo": item.photo, "caption": text[:1024]},
                )
                return
            except RuntimeError:
                pass  # photo refusée : on envoie le texte seul
        telegram_call(self.tg_token, "sendMessage", {"chat_id": self.tg_chat, "text": text})


# --------------------------------------------------------------------------
# Mémoire des annonces déjà vues
# --------------------------------------------------------------------------
class SeenStore:
    def __init__(self, path: Path):
        self.path = path
        data: dict[str, list[int]] = {}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                log.warning("%s illisible, on repart de zéro.", path)
        meta = data.pop("_meta", {}) if isinstance(data, dict) else {}
        self.failures: int = int(meta.get("consecutive_failures", 0))
        self.resend_done: str = str(meta.get("resend_done", ""))
        self.last_attempt: float = float(meta.get("last_attempt", 0))
        self.data: dict[str, set[int]] = {k: set(v) for k, v in data.items()}

    def has_search(self, name: str) -> bool:
        return name in self.data

    def seen(self, name: str, item_id: int) -> bool:
        return item_id in self.data.get(name, ())

    def add(self, name: str, ids) -> None:
        current = self.data.setdefault(name, set())
        current.update(ids)
        # On garde les 5000 plus récents pour que le fichier ne grossisse pas indéfiniment.
        if len(current) > 5000:
            self.data[name] = set(sorted(current)[-5000:])

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        payload: dict = {k: sorted(v) for k, v in self.data.items()}
        payload["_meta"] = {
            "consecutive_failures": self.failures,
            "resend_done": self.resend_done,
            "last_attempt": self.last_attempt,
        }
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self.path)


# --------------------------------------------------------------------------
# Boucle principale
# --------------------------------------------------------------------------
def _parse_items(raw_items: list[dict], domain: str) -> list[Item]:
    items = []
    for d in raw_items:
        try:
            items.append(Item.from_api(d, domain))
        except (KeyError, TypeError, ValueError) as e:
            log.debug("Annonce ignorée (format inattendu) : %s", e)
    return items


def fetch_items(client: VintedClient, search: Search, per_page: int) -> list[Item]:
    """Récupère les annonces. Avec des coloris : réunion de (couleur Vinted choisie)
    et de (toutes couleurs, mais titre qui cite le nom du coloris)."""
    if not search.uses_colorways:
        return _parse_items(client.search(search.build_params(per_page)), client.domain)

    merged: dict[int, Item] = {}
    if search.vinted_colors:
        for it in _parse_items(client.search(search.color_params(per_page)), client.domain):
            merged[it.id] = it
    if search.colorway_names:
        time.sleep(1)
        for it in _parse_items(client.search(search.build_params(per_page)), client.domain):
            if it.id not in merged and search.title_has_colorway(it):
                merged[it.id] = it
    # Plus récentes d'abord, comme Vinted.
    return sorted(merged.values(), key=lambda i: i.id, reverse=True)


def run_search(
    client: VintedClient,
    search: Search,
    store: SeenStore,
    notifier: Notifier,
    notify_existing: bool,
    per_page: int,
    send_all: bool = False,
) -> int:
    items = fetch_items(client, search, per_page)

    search.last_total = len(items)
    search.last_matching = sum(1 for i in items if matches(i, search)[0])
    if send_all:
        return _send_all(search, items, store, notifier)

    first_run = not store.has_search(search.name)
    new_count = 0
    for item in reversed(items):  # du plus ancien au plus récent
        if store.seen(search.name, item.id):
            continue
        ok, reason = matches(item, search)
        if not ok:
            log.debug("Refusée [%s] %s : %s", search.name, item.title, reason)
            continue
        if first_run and not notify_existing:
            continue
        notifier.send(search, item)
        new_count += 1

    store.add(search.name, [i.id for i in items])
    if first_run and not notify_existing:
        log.info(
            "[%s] Première recherche : %d annonces existantes mémorisées, "
            "tu seras prévenu des prochaines.",
            search.name,
            len(items),
        )
    return new_count


MAX_SEND_ALL = 50
# Une alerte (exécution en échec + e-mail GitHub) seulement après plusieurs échecs
# d'affilée, soit environ 15 minutes de panne : un raté isolé de Vinted est ignoré.
FAILURES_BEFORE_ALERT = 3
# Pendant une panne prolongée : une tentative par heure, et une seule alerte.
BLOCKED_RETRY_SECONDS = 3600


def _send_all(search: Search, items: list[Item], store: SeenStore, notifier: Notifier) -> int:
    """Envoie toutes les annonces actuellement en ligne qui correspondent aux critères."""
    matching = []
    for i in items:
        ok, reason = matches(i, search)
        if ok:
            matching.append(i)
        else:
            log.info("  ✗ écartée (%s) : %s — %s", reason, i.title, i.url)
    log.info(
        "[%s] %d annonce(s) renvoyée(s) par Vinted, %d correspondent à tes critères.",
        search.name,
        len(items),
        len(matching),
    )
    header = (
        f"📋 [{search.name}] {len(matching)} annonce(s) actuellement en ligne"
        + (f", envoi des {MAX_SEND_ALL} plus récentes" if len(matching) > MAX_SEND_ALL else "")
        + (" :" if matching else ". Rien ne correspond pour l'instant.")
    )
    try:
        notifier.send_text(header)
    except (requests.RequestException, RuntimeError) as e:
        log.warning("Notification échouée : %s", e)
    to_send = matching[:MAX_SEND_ALL]
    for item in reversed(to_send):  # la plus récente arrive en dernier
        notifier.send(search, item)
        time.sleep(0.5)  # Telegram limite le nombre de messages par seconde
    store.add(search.name, [i.id for i in items])
    return len(to_send)


def heartbeat_text(searches: list[Search], errors: dict[str, str]) -> str:
    lines = ["🤖 Récap du jour : le bot Vinted tourne (une recherche toutes les 5 min)."]
    for s in searches:
        if s.name in errors:
            lines.append(f"⚠️ {s.name} : la dernière recherche a échoué ({errors[s.name][:150]})")
        else:
            lines.append(
                f"✅ {s.name} : {s.last_matching} annonce(s) en ligne correspondent "
                f"à tes critères (sur {s.last_total} renvoyées par Vinted)."
            )
    return "\n".join(lines)


def send_heartbeat(notifier: Notifier, searches: list[Search], errors: dict[str, str]) -> None:
    try:
        notifier.send_text(heartbeat_text(searches, errors))
    except (requests.RequestException, RuntimeError) as e:
        log.warning("Récapitulatif non envoyé : %s", e)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Bot de surveillance Vinted")
    parser.add_argument("-c", "--config", default="config.yaml", type=Path)
    parser.add_argument("--once", action="store_true", help="une seule passe puis arrêt")
    parser.add_argument(
        "--show-existing",
        action="store_true",
        help="affiche aussi les annonces déjà en ligne au premier passage",
    )
    parser.add_argument(
        "--send-all",
        action="store_true",
        help="envoie toutes les annonces actuellement en ligne qui correspondent",
    )
    parser.add_argument(
        "--heartbeat",
        action="store_true",
        help="envoie un récapitulatif sur Telegram/Discord après la recherche",
    )
    parser.add_argument(
        "--test-notification",
        action="store_true",
        help="envoie un message de test sur Discord/Telegram puis s'arrête",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    cfg = load_config(args.config)
    searches = [Search.from_dict(s) for s in cfg["searches"]]
    interval = float(cfg.get("interval_seconds", 60))
    per_page = int(cfg.get("per_page", 96))
    notify_existing = args.show_existing or bool(cfg.get("notify_existing_on_start", False))

    # Renvoi unique de tout ce qui est en ligne : il suffit de changer la valeur
    # « resend_all » dans config.yaml (par ex. la date du jour).
    resend_token = str(cfg.get("resend_all") or "")

    client = VintedClient(domain_from_config(cfg))
    notifier = Notifier(cfg.get("notifications") or {})
    store = SeenStore(Path(cfg.get("seen_file", "seen_items.json")))

    if args.test_notification:
        if not notifier.configured:
            sys.exit(
                "Aucune notification configurée : vérifie que les secrets GitHub "
                "TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID existent (noms exacts)."
            )
        try:
            notifier.send_text(
                "✅ Bot Vinted connecté ! Tu recevras ici les nouvelles annonces de : "
                + ", ".join(s.name for s in searches)
            )
        except (requests.RequestException, RuntimeError) as e:
            sys.exit(f"Envoi impossible : {e}")
        return

    # Quand Vinted refuse l'accès plusieurs fois de suite, on ralentit : une seule
    # tentative par heure au lieu de toutes les 5 minutes, sans alerte à chaque fois.
    if args.once and not (args.send_all or args.test_notification) and store.failures >= FAILURES_BEFORE_ALERT:
        wait = BLOCKED_RETRY_SECONDS - (time.time() - store.last_attempt)
        if wait > 0:
            log.info(
                "Vinted refuse l'accès depuis %d recherches : pause, prochain essai dans %d min.",
                store.failures,
                int(wait // 60) + 1,
            )
            return

    log.info(
        "Surveillance de %d recherche(s) sur %s, toutes les %ss. Ctrl+C pour arrêter.",
        len(searches),
        client.domain,
        int(interval),
    )
    failures = 0
    errors: dict[str, str] = {}
    try:
        while True:
            failures = 0
            errors.clear()
            for s in searches:
                try:
                    resend = bool(resend_token) and resend_token != store.resend_done
                    n = run_search(
                        client, s, store, notifier, notify_existing, per_page,
                        args.send_all or resend,
                    )
                    log.info("[%s] %d nouvelle(s) annonce(s).", s.name, n)
                except (requests.RequestException, RuntimeError, ValueError) as e:
                    failures += 1
                    errors[s.name] = str(e)
                    log.error("[%s] Erreur : %s", s.name, e)
                store.save()
                time.sleep(random.uniform(2, 5))  # petite pause entre deux recherches
            if args.once:
                break
            # Un peu d'aléatoire pour ne pas interroger Vinted à intervalle fixe.
            time.sleep(interval * random.uniform(0.85, 1.15))
    except KeyboardInterrupt:
        log.info("Arrêt demandé.")
    finally:
        store.save()
    if args.heartbeat:
        send_heartbeat(notifier, searches, errors)
    if resend_token and resend_token != store.resend_done and failures == 0:
        store.resend_done = resend_token
        store.save()
        log.info("Renvoi complet « %s » effectué.", resend_token)
    if args.once:
        all_failed = failures == len(searches)
        store.failures = store.failures + 1 if all_failed else 0
        store.last_attempt = time.time()
        store.save()
        if all_failed and store.failures == FAILURES_BEFORE_ALERT:
            # Code d'erreur : GitHub Actions marque l'exécution en échec et envoie un e-mail.
            sys.exit(
                f"Toutes les recherches ont échoué {store.failures} fois de suite."
            )
        if all_failed:
            log.warning(
                "Échec %d/%d : probablement passager, pas d'alerte pour l'instant.",
                store.failures,
                FAILURES_BEFORE_ALERT,
            )


if __name__ == "__main__":
    main()
