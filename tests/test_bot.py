import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import vinted_bot as vb


def make_item(**over):
    d = {
        "id": 1,
        "title": "Veste en jean Levi's bleue",
        "price": {"amount": "25.0", "currency_code": "EUR"},
        "total_item_price": {"amount": "27.45", "currency_code": "EUR"},
        "brand_title": "Levi's",
        "size_title": "M / 38 / 10",
        "status": "Très bon état",
        "url": "https://www.vinted.fr/items/1-veste",
        "photo": {"url": "https://img/1.jpg"},
        "user": {"login": "vendeur"},
    }
    d.update(over)
    return vb.Item.from_api(d, "www.vinted.fr")


def search(**over):
    base = dict(
        name="t",
        search_text="veste en jean",
        price_min=5,
        price_max=40,
        brands=["levis", "Levi's"],
        sizes=["M"],
        colors=["bleu"],
        conditions=["tres_bon_etat", "neuf_avec_etiquette"],
        exclude=["enfant"],
    )
    base.update(over)
    return vb.Search.from_dict(base)


def test_item_parsing():
    it = make_item()
    assert it.price == 25.0 and it.total_price == 27.45 and it.currency == "EUR"
    assert vb.Item.from_api({"id": 2, "price": "12,5"}, "www.vinted.fr").price == 12.5


def test_match_ok():
    assert vb.matches(make_item(), search()) == (True, "")


def test_rejections():
    s = search()
    assert not vb.matches(make_item(price={"amount": "60", "currency_code": "EUR"}), s)[0]
    assert not vb.matches(make_item(brand_title="Zara"), s)[0]
    assert not vb.matches(make_item(size_title="XL / 44"), s)[0]
    assert not vb.matches(make_item(status="Satisfaisant"), s)[0]
    assert not vb.matches(make_item(title="Veste jean enfant bleue"), s)[0]
    assert not vb.matches(make_item(title="Veste en jean noire"), s)[0]


def test_size_number_matches():
    assert vb.matches(make_item(), search(sizes=["38"]))[0]
    assert not vb.matches(make_item(size_title="L / 40"), search(sizes=["38"]))[0]


def test_build_params_from_criteria():
    p = search().build_params()
    assert p["search_text"] == "veste en jean"
    assert p["price_from"] == "5" and p["price_to"] == "40"
    assert p["attribute_ids[status]"] == "2,6"
    assert "status_ids" not in p
    assert p["order"] == "newest_first"


def test_vinted_url_conversion():
    url = (
        "https://www.vinted.fr/catalog?search_text=veste&catalog[]=1206"
        "&brand_ids[]=53&brand_ids[]=88&size_ids[]=208&time=123&page=2"
    )
    p = vb.params_from_vinted_url(url)
    assert p == {
        "search_text": "veste",
        "attribute_ids[catalog]": "1206",
        "attribute_ids[brand]": "53,88",
        "attribute_ids[size]": "208",
    }
    assert vb.domain_from_config({"searches": [{"vinted_url": url}]}) == "www.vinted.fr"


def test_bad_condition_rejected():
    try:
        search(conditions=["comme neuf"])
    except ValueError:
        return
    raise AssertionError("état invalide accepté")


class FakeClient:
    domain = "www.vinted.fr"

    def __init__(self, batches):
        self.batches = batches

    def search(self, params):
        return self.batches.pop(0)


class CollectNotifier:
    def __init__(self):
        self.sent = []

    def send(self, s, item):
        self.sent.append(item.id)


def raw(i, **over):
    d = {"id": i, "title": "Veste en jean bleue", "price": "20", "brand_title": "Levi's",
         "size_title": "M", "status": "Très bon état"}
    d.update(over)
    return d


def test_run_search_only_notifies_new(tmp_path):
    store = vb.SeenStore(tmp_path / "seen.json")
    client = FakeClient([
        [raw(1), raw(2)],                          # premier passage : mémorisé seulement
        [raw(3), raw(4, brand_title="Zara"), raw(1), raw(2)],
        [raw(3), raw(1)],
    ])
    n = CollectNotifier()
    s = search()
    assert vb.run_search(client, s, store, n, False, 96) == 0
    assert vb.run_search(client, s, store, n, False, 96) == 1
    assert vb.run_search(client, s, store, n, False, 96) == 0
    assert n.sent == [3]
    store.save()
    assert vb.SeenStore(tmp_path / "seen.json").seen("t", 4)


def test_arcteryx_cerium():
    s = vb.Search.from_dict(dict(
        name="cerium", search_text="arc'teryx cerium", price_max=315,
        brands=["Arc'teryx"], sizes=["M"], must_include=["cerium"],
        conditions=["neuf_avec_etiquette"], exclude=["femme", "women"],
    ))
    good = make_item(title="Arc’teryx cérium M", brand_title="Arc'teryx", size_title="M",
                     status="Neuf avec étiquette",
                     price={"amount": "315.0", "currency_code": "EUR"})
    assert vb.matches(good, s) == (True, "")
    assert not vb.matches(make_item(title="Arc'teryx Atom M", brand_title="Arc'teryx",
                                    size_title="M", status="Neuf avec étiquette",
                                    price="200"), s)[0]
    assert not vb.matches(make_item(title="Arc'teryx Cerium Women's", brand_title="Arc'teryx",
                                    size_title="M", status="Neuf avec étiquette",
                                    price="200"), s)[0]


def test_telegram_error_is_readable(monkeypatch):
    class R:
        ok, status_code = False, 400
        def json(self):
            return {"ok": False, "description": "Bad Request: chat not found"}
    monkeypatch.setattr(vb.requests, "post", lambda *a, **k: R())
    try:
        vb.telegram_call("SECRET123", "sendMessage", {"chat_id": "1", "text": "x"})
    except RuntimeError as e:
        msg = str(e)
        assert "chat not found" in msg and "Démarrer" in msg and "SECRET123" not in msg
    else:
        raise AssertionError("aucune erreur levée")


NEW_API_ITEM = {
    "content_source": "search",
    "favourite_count": 9,
    "id": 7001,
    "is_favourite": False,
    "item_box": {
        "accessibility_label": "Arc’teryx cérium M, Marque : Arc'teryx, 315,00 €, 331,45 €",
        "first_line": "Arc'teryx",
        "second_line": "M · Neuf avec étiquette",
        "item_id": 7001,
    },
    "photo": {"full_size_url": "https://images1.vinted.net/x.jpg"},
    "price": {"amount": "315.0", "currency_code": "EUR"},
    "path": "/items/7001-arcteryx-cerium",
}


def cerium_search():
    return vb.Search.from_dict(dict(
        name="cerium", search_text="arc'teryx cerium", price_max=315,
        brands=["Arc'teryx"], sizes=["M"], must_include=["cerium"],
        conditions=["neuf_avec_etiquette"], exclude=["femme", "women"],
    ))


def test_new_api_item_format():
    it = vb.Item.from_api(NEW_API_ITEM, "www.vinted.fr")
    assert (it.id, it.brand, it.size, it.condition) == (7001, "Arc'teryx", "M", "Neuf avec étiquette")
    assert it.title == "Arc’teryx cérium M"
    assert it.url == "https://www.vinted.fr/items/7001-arcteryx-cerium"
    assert it.photo.endswith("x.jpg") and it.price == 315.0
    assert vb.matches(it, cerium_search()) == (True, "")


def test_new_api_item_minimal_is_not_wrongly_rejected():
    d = {"id": 5, "price": "200", "item_box": {
        "accessibility_label": "Doudoune Arcteryx Cerium noire, Marque : Arc'teryx"}}
    it = vb.Item.from_api(d, "www.vinted.fr")
    assert vb.matches(it, cerium_search())[0]


class FakeResp:
    def __init__(self, status=200, json_data=None, cookies=None, headers=None, text=""):
        self.status_code, self._json = status, json_data
        self.cookies, self.headers, self.text = cookies or {}, headers or {}, text
        self.ok = status < 400

    def json(self):
        return self._json

    def raise_for_status(self):
        if not self.ok:
            raise vb.requests.HTTPError(str(self.status_code))


def test_client_uses_new_endpoint(monkeypatch):
    calls = []
    client = vb.VintedClient("www.vinted.fr")

    def home(url, **kw):
        calls.append(("home", url))
        return FakeResp(cookies={"access_token_web": "TOK"}, headers={"X-Anon-Id": "ANON"})

    def api(url, params=None, headers=None, **kw):
        calls.append(("api", url, dict(params), headers))
        if "order" in params:
            return FakeResp(400, text="invalid order")
        return FakeResp(json_data={"items": [NEW_API_ITEM]})

    monkeypatch.setattr(client.http, "get", home)
    monkeypatch.setattr(vb.requests, "get", api)
    items = client.search(cerium_search().build_params())
    assert items == [NEW_API_ITEM]
    assert calls[0] == ("home", "https://www.vinted.fr/")
    _, url, params, headers = calls[1]
    assert url == "https://api.vinted.fr/svc-catalogue/items"
    assert params["attribute_ids[status]"] == "6" and params["price_to"] == "315"
    assert headers["Cookie"] == "access_token_web=TOK" and headers["X-Anon-Id"] == "ANON"
    assert headers["Locale"] == "fr-FR"
    assert "order" not in calls[2][2]  # nouvel essai sans tri après un 400


class TextNotifier(CollectNotifier):
    def __init__(self):
        super().__init__()
        self.texts = []

    def send_text(self, text):
        self.texts.append(text)


def test_send_all_sends_current_matching_items(tmp_path, monkeypatch):
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    store = vb.SeenStore(tmp_path / "seen.json")
    store.add("t", [1, 2])  # déjà vues : elles doivent quand même partir
    client = FakeClient([[raw(1), raw(2), raw(3, brand_title="Zara")]])
    n = TextNotifier()
    assert vb.run_search(client, search(), store, n, False, 96, send_all=True) == 2
    assert sorted(n.sent) == [1, 2] and "2 annonce(s)" in n.texts[0]


def test_heartbeat_text(tmp_path):
    s = search()
    store = vb.SeenStore(tmp_path / "seen.json")
    vb.run_search(FakeClient([[raw(1), raw(2, brand_title="Zara")]]), s, store,
                  CollectNotifier(), False, 96)
    txt = vb.heartbeat_text([s, search(name="autre")], {"autre": "HTTP 404"})
    assert "1 annonce(s)" in txt and "sur 2" in txt and "⚠️ autre" in txt


def test_failure_counter_persists(tmp_path):
    p = tmp_path / "seen.json"
    st = vb.SeenStore(p)
    st.add("t", [1]); st.failures = 2; st.save()
    st2 = vb.SeenStore(p)
    assert st2.failures == 2 and st2.seen("t", 1) and "_meta" not in st2.data


def test_isolated_failure_does_not_alert(tmp_path, monkeypatch):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"seen_file: {tmp_path / 's.json'}\nsearches:\n  - name: t\n    search_text: x\n")
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    def boom(self, params):
        raise RuntimeError("HTTP 503")
    monkeypatch.setattr(vb.VintedClient, "search", boom)
    vb.main(["-c", str(cfg), "--once"])           # 1er échec : pas d'alerte
    vb.main(["-c", str(cfg), "--once"])           # 2e
    try:
        vb.main(["-c", str(cfg), "--once"])       # 3e : alerte
    except SystemExit as e:
        assert "3 fois" in str(e.code)
    else:
        raise AssertionError("pas d'alerte au 3e échec")


def test_client_retries_server_errors(monkeypatch):
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    client = vb.VintedClient("www.vinted.fr")
    client.token = "TOK"
    answers = [FakeResp(502), FakeResp(json_data={"items": [NEW_API_ITEM]})]
    monkeypatch.setattr(vb.requests, "get", lambda *a, **k: answers.pop(0))
    assert client.search({"search_text": "x"}) == [NEW_API_ITEM]


def test_colorways_union(tmp_path, monkeypatch):
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    s = vb.Search.from_dict(dict(
        name="c", search_text="cerium", vinted_colors=["vert_fonce", "marine"],
        colorway_names=["dark jade", "black sapphire"]))
    assert s.color_params()["attribute_ids[colour]"] == "28,27"
    calls = []

    class C:
        domain = "www.vinted.fr"
        def search(self, params):
            calls.append(params)
            if "attribute_ids[colour]" in params:
                return [raw(10, title="Cerium vert")]
            return [raw(10, title="Cerium vert"), raw(11, title="Cerium Black Sapphire M"),
                    raw(12, title="Cerium noire")]

    items = vb.fetch_items(C(), s, 96)
    assert [i.id for i in items] == [11, 10]
    assert "attribute_ids[colour]" not in calls[1]


def test_unknown_vinted_color_rejected():
    try:
        vb.Search.from_dict(dict(name="x", vinted_colors=["fuchsia"]))
    except ValueError:
        return
    raise AssertionError("couleur inconnue acceptée")


def test_real_config_loads():
    import yaml
    cfg = yaml.safe_load(open(Path(__file__).resolve().parent.parent / "config.yaml"))
    s = vb.Search.from_dict(cfg["searches"][0])
    assert s.uses_colorways and s.color_params()["attribute_ids[colour]"]


def test_resend_all_runs_once(tmp_path, monkeypatch):
    cfg = tmp_path / "c.yaml"
    seen = tmp_path / "s.json"
    cfg.write_text(f'seen_file: {seen}\nresend_all: "r1"\nsearches:\n  - name: t\n    search_text: x\n')
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    monkeypatch.setattr(vb.VintedClient, "search", lambda self, p: [raw(1), raw(2)])
    sent = []
    monkeypatch.setattr(vb.Notifier, "send", lambda self, s, i: sent.append(i.id))
    monkeypatch.setattr(vb.Notifier, "send_text", lambda self, t: None)
    st = vb.SeenStore(seen); st.add("t", [1, 2]); st.save()   # déjà envoyées
    vb.main(["-c", str(cfg), "--once"])
    assert sorted(sent) == [1, 2]                              # renvoyées
    vb.main(["-c", str(cfg), "--once"])
    assert sorted(sent) == [1, 2]                              # une seule fois


def test_backoff_after_repeated_failures(tmp_path, monkeypatch):
    cfg = tmp_path / "c.yaml"
    cfg.write_text(f"seen_file: {tmp_path / 's.json'}\nsearches:\n  - name: t\n    search_text: x\n")
    monkeypatch.setattr(vb.time, "sleep", lambda s: None)
    calls = []
    def boom(self, params):
        calls.append(1)
        raise RuntimeError("HTTP 403")
    monkeypatch.setattr(vb.VintedClient, "search", boom)
    vb.main(["-c", str(cfg), "--once"])
    vb.main(["-c", str(cfg), "--once"])
    try:
        vb.main(["-c", str(cfg), "--once"])   # 3e échec : une alerte
    except SystemExit:
        pass
    vb.main(["-c", str(cfg), "--once"])       # pause : Vinted n'est pas sollicité
    assert len(calls) == 3
    st = vb.SeenStore(tmp_path / "s.json")
    st.last_attempt -= 3700; st.save()
    vb.main(["-c", str(cfg), "--once"])       # 1 h plus tard : nouvel essai, sans alerte
    assert len(calls) == 4
