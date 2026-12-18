"""Builds app/evaluation/quality_v1.jsonl (run once; the JSONL is the committed artifact). Synthetic, fictional brands only,
written to cover patterns (not copied from crawled articles). Labels are the author's judgement; see README."""
import json
from pathlib import Path

S = []  # signal cases: (id, tags, title, summary, content, brand, others, signal, responsible, opportunity)
def sig(i, tags, title, brand, *, summary=None, content=None, others=(), signal, responsible=True, opportunity):
    S.append({"type": "signal", "id": i, "tags": tags, "title": title, "summary": summary, "content": content,
              "brand": brand, "others": list(others), "expect": {"signal": signal, "responsible": responsible,
                                                                  "opportunity": opportunity}})

# --- clear creator-marketing activity
sig("s01", ["direct"], "Velmora ropes in cricketer Arjun Mehta as brand ambassador", "Velmora", signal=True, opportunity=True)
sig("s02", ["direct"], "Quintor launches influencer campaign with 40 fitness creators", "Quintor", signal=True, opportunity=True)
sig("s03", ["direct", "open_call"], "Brisa invites content creators to apply for its creator programme", "Brisa", signal=True, opportunity=True)
sig("s04", ["direct"], "Tarvo signs title sponsorship deal for city marathon", "Tarvo", signal=True, opportunity=True)
sig("s05", ["plausible"], "Nimbuu launches new range of flavoured sparkling water", "Nimbuu",
    summary="The drinks are available on its online store and at outlets across Mumbai.", signal=True, opportunity=True)
sig("s06", ["plausible"], "Orrin unveils festive campaign for Diwali", "Orrin", summary="The digital campaign targets young shoppers.",
    signal=True, opportunity=True)
sig("s07", ["plausible"], "Kalvi launches its first wireless earbuds in India", "Kalvi", summary="Priced at Rs 2,999, available on e-commerce platforms.",
    signal=True, opportunity=True)
sig("s08", ["plausible", "content"], "Mirelle expands into haircare", "Mirelle",
    content="Mirelle has launched a new haircare line for consumers. The brand said the range will be promoted through a "
            "social media campaign with beauty creators across Instagram and YouTube over the coming weeks.",
    signal=True, opportunity=True)
sig("s09", ["direct", "partner"], "Velmora and Quintor announce co-branded campaign with creators", "Quintor", others=["Velmora"],
    signal=True, opportunity=True)
sig("s10", ["b2b", "plausible"], "Sparkfield launches AI tools for marketers and agencies", "Sparkfield", signal=True, opportunity=True)
sig("s11", ["b2b", "plausible"], "Ledgerly introduces analytics platform for D2C brands", "Ledgerly", signal=True, opportunity=True)
# --- hard negatives: commercial but not creator-marketing
sig("n01", ["hard_negative", "operational"], "Kalvi launches new repair programme for older phones", "Kalvi", signal=True, opportunity=False)
sig("n02", ["hard_negative", "operational"], "Vistagram rolls out new features limiting teenagers' screen time", "Vistagram", signal=True, opportunity=False)
sig("n03", ["hard_negative", "industrial", "b2b"], "Solarix partners with Brenn Energy to develop high-efficiency solar panels", "Solarix",
    others=["Brenn Energy"], signal=True, opportunity=False)
sig("n04", ["hard_negative", "industrial"], "Tarvo to invest Rs 800 crore in new manufacturing plant", "Tarvo", signal=False, opportunity=False)
sig("n05", ["hard_negative", "corporate"], "Orrin acquires majority stake in Pellux", "Orrin", others=["Pellux"], signal=False, opportunity=False)
sig("n06", ["hard_negative", "corporate"], "Nimbuu appoints Ravi Shah as chief marketing officer", "Nimbuu", signal=False, opportunity=False)
sig("n07", ["hard_negative", "corporate"], "Brisa reports 22% rise in quarterly profit", "Brisa", signal=False, opportunity=False)
sig("n08", ["hard_negative", "operational"], "Quintor launches new customer support centre in Pune", "Quintor", signal=True, opportunity=False)
sig("n09", ["hard_negative", "operational"], "Ledgerly announces privacy policy update for users", "Ledgerly", signal=False, opportunity=False)
sig("n10", ["hard_negative", "industrial"], "Velmora partners with Corvane to set up a battery cell plant", "Velmora", others=["Corvane"],
    signal=True, opportunity=False)
# --- role / responsibility
sig("r01", ["role", "agency"], "Pixelhaus bags creative mandate for Nimbuu", "Pixelhaus", others=["Nimbuu"], signal=False, responsible=False, opportunity=False)
sig("r02", ["role", "agency"], "Pixelhaus bags creative mandate for Nimbuu", "Nimbuu", others=["Pixelhaus"], signal=True, opportunity=True)
sig("r03", ["role", "incidental"], "Creators share their favourite Diwali recipes", "Kalvi",
    summary="One creator mentioned using a Kalvi blender at home.", signal=False, responsible=False, opportunity=False)
sig("r04", ["role", "publisher"], "Brandwire Weekly: five campaigns that caught our eye", "Brandwire Weekly", signal=False, responsible=False, opportunity=False)
# --- syndicated / duplicated phrasing (should classify consistently)
sig("y01", ["syndicated"], "Velmora ropes in cricketer Arjun Mehta as its new brand ambassador", "Velmora", signal=True, opportunity=True)
sig("y02", ["syndicated"], "Cricketer Arjun Mehta named Velmora brand ambassador", "Velmora", signal=True, opportunity=True)
# --- ambiguous / weak
sig("a01", ["ambiguous"], "Brisa could tap influencers next year, says analyst", "Brisa", signal=False, opportunity=False)
sig("a02", ["ambiguous"], "What Orrin's new logo says about the brand", "Orrin", signal=False, opportunity=False)
sig("a03", ["ambiguous", "content"], "Industry roundup: festive season sales", "Kalvi",
    content="Several brands are preparing for the festive season. Retail analysts expect strong demand.", signal=False,
    responsible=False, opportunity=False)
# --- multilingual (rules are English-only: expected to be missed; reported as a limitation)
sig("m01", ["multilingual", "unsupported"], "वेल्मोरा ने क्रिकेटर अर्जुन मेहता को ब्रांड एंबेसडर बनाया", "वेल्मोरा", signal=True, opportunity=True)
sig("m02", ["multilingual", "unsupported"], "Velmora lance une campagne avec des influenceurs", "Velmora", signal=True, opportunity=True)

I = []  # industry: (name, contexts, expected key or None)
def ind(i, name, contexts, expect, tags=()):
    I.append({"type": "industry", "id": i, "tags": list(tags), "name": name, "contexts": contexts, "expect": expect})
ind("i01", "Glowmint Skincare", ["launches vitamin C serum"], "beauty_personal_care")
ind("i02", "Strivo", ["launches running shoes for marathon runners", "sportswear brand"], "fashion_apparel")
ind("i03", "Zentrapay", ["digital payments app adds UPI credit", "fintech startup"], "finance_fintech")
ind("i04", "Kalvi", ["smartphone maker launches earbuds", "consumer electronics"], "consumer_electronics")
ind("i05", "Nimbuu", ["beverage brand launches sparkling water", "drinks"], "food_beverage")
ind("i06", "Orrin", ["company"], None, ["abstain"])
ind("i07", "Learnex", ["edtech platform for students", "online courses"], "education")
ind("i08", "Tarvo Motors", ["electric scooter launch", "two-wheeler"], "automotive")
ind("i09", "Brisa", ["AI assistant for students and schools", "app launch", "smartphone app"], None, ["ambiguous"])
ind("i10", "Voyago", ["travel booking app offers holiday packages", "hotels and flights"], "travel_hospitality")

D = []  # identity: two brands -> same organization?
def ide(i, a, b, same, tags=()):
    D.append({"type": "identity", "id": i, "tags": list(tags), "a": a, "b": b, "same": same})
ide("d01", {"names": ["Hamvio"], "domain": "hamvio.com", "state": "website_verified"},
    {"names": ["Hamvio Digital Media"], "domain": "hamvio.com", "state": "provisional"}, True)
ide("d02", {"names": ["Hamvio"], "domain": "hamvio.com", "state": "website_verified"},
    {"names": ["Hamvio Digital Media"], "domain": "hamvio.com", "state": "website_verified"}, True)
ide("d03", {"names": ["Tata Velo"], "domain": "tatavelo.in", "state": "website_verified"},
    {"names": ["Tata Brew"], "domain": "tatabrew.in", "state": "website_verified"}, False, ["hard_negative"])
ide("d04", {"names": ["Apex"], "domain": "apexfoods.in", "state": "website_verified"},
    {"names": ["Apex Motors"], "domain": "apexmotors.com", "state": "provisional"}, False, ["hard_negative"])
ide("d05", {"names": ["Hindustan Kelvon", "HKL"], "domain": None, "state": "curated"},
    {"names": ["HKL"], "domain": None, "state": "provisional"}, True, ["alias"])
ide("d06", {"names": ["Nova"], "domain": None, "state": "provisional"},
    {"names": ["Novana Labs"], "domain": None, "state": "provisional"}, False, ["hard_negative", "similar_name"])
ide("d07", {"names": ["Quintor India"], "domain": "quintor.com", "state": "website_verified"},
    {"names": ["Quintor"], "domain": "quintor.com", "state": "website_verified"}, True)
ide("d08", {"names": ["Meridian"], "domain": "meridian.com", "state": "curated"},
    {"names": ["Meridian Group"], "domain": "meridian.com", "state": "curated"}, True, ["curated_pair"])

A = []  # alias matching in text
def ali(i, name, forms, text, expect, tags=()):
    A.append({"type": "alias", "id": i, "tags": list(tags), "name": name, "forms": forms, "text": text, "expect": expect})
ali("al01", "Hindustan Kelvon", ["Hindustan Kelvon", "HKL"], "HKL launches campaign with creators", True)
ali("al02", "Hindustan Kelvon", ["Hindustan Kelvon", "HKL"], "HKLM index rises", False, ["hard_negative"])
ali("al03", "Velmora", ["Velmora"], "Velmora's new campaign", True)
ali("al04", "Apex", ["Apex"], "the apex court ruled", True, ["ambiguous_common_word"])
ali("al05", "Brisa", ["Brisa"], "Brisanto launches app", False, ["hard_negative"])
ali("al06", "M&Co", ["M&Co"], "M&Co ropes in actor", True)

C = []  # compatibility: one event, several creators with graded relevance (0 none, 1 plausible, 2 strong)
def comp(i, event, creators, tags=()):
    C.append({"type": "compat", "id": i, "tags": list(tags), "event": event, "creators": creators})
cr = lambda cid, cats, kw=(), desc=None, rel=0: {"id": cid, "categories": cats, "keywords": list(kw), "description": desc, "relevance": rel}
comp("c01", {"title": "Glowmint launches vitamin C serum with beauty creators", "industries": {"beauty_personal_care": False},
             "audience": "consumer", "relevance": "direct", "signal_type": "influencer_campaign"},
     [cr("beauty1", ["beauty"], ["skincare"], rel=2), cr("fashion1", ["fashion"], ["streetwear"], rel=1),
      cr("tech1", ["technology"], ["gadgets"], rel=0), cr("food1", ["food"], ["recipes"], rel=0)])
comp("c02", {"title": "Sparkfield launches AI tools for marketers and agencies", "industries": {"technology_software": False},
             "audience": "business", "relevance": "plausible", "signal_type": "product_launch"},
     [cr("b2b1", ["technology"], ["marketing", "saas"], "I review marketing tools for startups", rel=2),
      cr("tech2", ["technology"], ["smartphones", "gadgets"], rel=0), cr("edu1", ["education"], ["careers", "productivity"], rel=1),
      cr("game1", ["gaming"], ["esports"], rel=0)], ["b2b"])
comp("c03", {"title": "Kalvi launches new repair programme for older phones", "industries": {"consumer_electronics": False},
             "audience": "unknown", "relevance": "unlikely", "signal_type": "product_launch"},
     [cr("tech3", ["technology"], ["smartphones"], rel=0), cr("tech4", ["technology"], ["gadgets", "reviews"], rel=0)], ["hard_negative"])
comp("c04", {"title": "Brisa launches Gemini-style AI assistant app for smartphones", "industries": {"education": True},
             "audience": "consumer", "relevance": "plausible", "signal_type": "product_launch",
             "context": ["AI assistant app for smartphones", "technology launch"]},
     [cr("tech5", ["technology"], ["ai", "apps"], rel=2), cr("edu2", ["education"], ["exam prep"], rel=0),
      cr("life1", ["lifestyle"], ["home"], rel=0)], ["wrong_brand_industry"])
comp("c05", {"title": "Nimbuu launches sparkling water range", "industries": {"food_beverage": True},
             "audience": "consumer", "relevance": "plausible", "signal_type": "product_launch"},
     [cr("food2", ["food"], ["beverages", "drinks"], rel=2), cr("fit1", ["fitness"], ["hydration"], rel=1),
      cr("fin1", ["finance"], ["investing"], rel=0)], ["inferred_industry"])
comp("c06", {"title": "Tarvo signs title sponsorship for city marathon", "industries": {"automotive": False},
             "audience": "consumer", "relevance": "direct", "signal_type": "sponsorship"},
     [cr("run1", ["fitness", "sports"], ["running", "marathon"], rel=2), cr("auto1", ["automotive"], ["bikes"], rel=1),
      cr("beauty2", ["beauty"], ["makeup"], rel=0)])

# Phase 15D held-out compatibility cases: written and labelled BEFORE the embedding comparison was run, never used
# to choose a threshold (the runner reports them separately as tag "holdout_15d"). Labels: 2 strong, 1 plausible.
H = ["holdout_15d"]
comp("h01", {"title": "Peblo launches kids' learning tablet with parenting creators",
             "description": "Peblo will work with parents who create content about early learning.",
             "industries": {"consumer_electronics": False}, "audience": "consumer", "relevance": "direct",
             "signal_type": "influencer_campaign"},
     [cr("parent1", ["parenting"], ["kids", "toddlers"], "Mom of two sharing parenting and early learning tips", rel=2),
      cr("tech6", ["technology"], ["tablets", "reviews"], rel=1), cr("travel1", ["travel"], ["backpacking"], rel=0),
      cr("beauty3", ["beauty"], ["haircare"], rel=0)], H)
comp("h02", {"title": "Ruhaan Foods partners with home chefs for festive recipe series",
             "description": "The packaged-food brand commissions recipe videos from home cooks for Diwali.",
             "industries": {"food_beverage": False}, "audience": "consumer", "relevance": "direct",
             "signal_type": "influencer_campaign"},
     [cr("food3", ["food"], ["recipes", "baking"], "Home baker sharing festive recipes", rel=2),
      cr("life2", ["lifestyle"], ["festivals", "home decor"], rel=1), cr("game2", ["gaming"], ["fps"], rel=0)], H)
comp("h03", {"title": "Zentro launches cloud accounting software for small businesses",
             "description": "Zentro's invoicing and GST filing tool targets shop owners and freelancers.",
             "industries": {"technology_software": False}, "audience": "business", "relevance": "plausible",
             "signal_type": "product_launch"},
     [cr("fin2", ["finance"], ["small business", "taxes"], "I explain GST and accounting for small business owners", rel=2),
      cr("tech7", ["technology"], ["phones"], rel=0), cr("edu3", ["education"], ["upsc"], rel=0)], H + ["b2b"])
comp("h04", {"title": "Kirra signs cricketer as ambassador for its running shoe line",
             "description": "The sportswear brand's new running shoes will be promoted with fitness creators.",
             "industries": {"fitness_sports": False}, "audience": "consumer", "relevance": "plausible",
             "signal_type": "brand_ambassador"},
     [cr("run2", ["fitness"], ["running", "marathon training"], "Amateur marathoner documenting training", rel=2),
      cr("sport1", ["sports"], ["cricket"], rel=1), cr("fash2", ["fashion"], ["sneakers"], rel=1),
      cr("fin3", ["finance"], ["mutual funds"], rel=0)], H)
comp("h05", {"title": "Valora opens boutique hotel in Goa with travel creator stays",
             "description": "Valora invites travel creators for hosted stays at its new beach property.",
             "industries": {"travel_hospitality": False}, "audience": "consumer", "relevance": "direct",
             "signal_type": "influencer_campaign"},
     [cr("travel2", ["travel"], ["beaches", "hotels"], "Weekend getaways and hotel reviews", rel=2),
      cr("photo1", ["photography"], ["landscapes"], rel=1), cr("auto2", ["automotive"], ["suvs"], rel=0)], H)
comp("h06", {"title": "Orvia launches electric scooter with test-ride campaign",
             "description": "Orvia's commuter e-scooter launch includes creator test rides in Pune.",
             "industries": {"automotive": False}, "audience": "consumer", "relevance": "plausible",
             "signal_type": "product_launch"},
     [cr("auto3", ["automotive"], ["ev", "scooters"], "EV reviews and commuting tips", rel=2),
      cr("tech8", ["technology"], ["gadgets"], rel=1), cr("food4", ["food"], ["street food"], rel=0),
      cr("par2", ["parenting"], ["newborn"], rel=0)], H)
comp("h07", {"title": "Mirae Skin restructures its distribution network",
             "description": "The company appointed a new logistics partner for warehouses.",
             "industries": {"beauty_personal_care": False}, "audience": "business", "relevance": "unlikely",
             "signal_type": "partnership"},
     [cr("beauty4", ["beauty"], ["skincare"], rel=0), cr("life3", ["lifestyle"], ["wellness"], rel=0)],
     H + ["hard_negative"])
comp("h08", {"title": "Plexa launches budget gaming phone with esports creators",
             "description": "Plexa signs mobile esports streamers to showcase its gaming smartphone.",
             "industries": {"consumer_electronics": False}, "audience": "consumer", "relevance": "direct",
             "signal_type": "influencer_campaign"},
     [cr("game3", ["gaming"], ["bgmi", "mobile esports"], "Mobile esports streamer", rel=2),
      cr("tech9", ["technology"], ["smartphones", "reviews"], rel=2), cr("edu4", ["education"], ["coding"], rel=0)], H)

out = Path(__file__).with_name("quality_v1.jsonl")
with out.open("w", encoding="utf-8") as f:
    for row in S + I + D + A + C:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
print(out, len(S) + len(I) + len(D) + len(A) + len(C))
