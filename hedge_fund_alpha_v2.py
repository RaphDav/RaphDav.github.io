"""
Les hedge funds créent-ils encore de l'alpha ?  (version 2, décembre 2026)
Étude de cas, Gestion de portefeuilles, M2 GIF

Ce que fait le script
  1. Lit les indices BarclayHedge (*historical_data.xls) rangés à côté du script ou dans un sous-dossier.
  2. Télécharge les facteurs : Kenneth French, Fung-Hsieh (site de David Hsieh), FRED,
     et Bloomberg (bloomberg_prix.xlsx à côté du script) ou, à défaut, Yahoo Finance.
  3. Estime l'alpha selon plusieurs modèles, par sous-période, avec erreurs de Newey-West.
  4. Teste la rupture d'alpha, à date connue (janvier 2009) puis inconnue (sup-Wald, bootstrap).
  5. Vérifie la robustesse : bêtas retardés, délissage, tests multiples, autres modèles, sous-périodes.
  6. Prend le point de vue d'un investisseur 60/40, puis compare les indices aux ETF qui les imitent.
  7. Exporte un classeur Excel et quatre graphiques dans output_v2.

Installation :  pip install pandas numpy scipy statsmodels matplotlib openpyxl xlrd
"""
import io
import json
import re
import time
import urllib.request
import zipfile
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import statsmodels.api as sm
from statsmodels.stats.multitest import multipletests
from statsmodels.tsa.arima.model import ARIMA

# ============================================================================ 0. PARAMÈTRES
ICI = Path(__file__).resolve().parent if "__file__" in globals() else Path(".").resolve()
OUT, CACHE = ICI / "output_v2", ICI / "cache_v2"
DEBUT, RUPTURE, FIN = "1997-01", "2009-01", "2026-08"   # rendements définitifs seulement
NW = 6            # retards de Newey-West
FENETRE = 60      # mois, alpha glissant
POIDS_HF = 0.20   # part de hedge funds ajoutée au 60/40
GRAINE, N_BOOT, N_BOOT_RUPTURE = 20261222, 2000, 999

INDICES = {"Barclay Hedge Fund Index": "Hedge Fund Index", "Barclay Equity Long/Short Index": "Equity Long/Short",
           "Barclay Equity Market Neutral Index": "Equity Market Neutral", "Barclay Event Driven Index": "Event Driven",
           "Barclay Merger Arbitrage Index": "Merger Arbitrage", "Barclay Global Macro Index": "Global Macro",
           "Barclay Multi Strategy Index": "Multi Strategy"}
CTA = "BTOP50 (CTA)"   # sert seulement de comparaison à l'ETF DBMF
PAIRES = [("QAI", "Multi Strategy"), ("HDG", "Hedge Fund Index"), ("MNA", "Merger Arbitrage"),
          ("FTLS", "Equity Long/Short"), ("DBMF", CTA)]
FH7 = ["MKT", "SMB", "TERM", "CRED", "PTFSBD", "PTFSFX", "PTFSCOM"]
MODELES = {"MEDAF": ["MKT"], "Fama-French 3": ["MKT", "SMB", "HML"], "Carhart": ["MKT", "SMB", "HML", "MOM"],
           "Fama-French 5": ["MKT", "SMB", "HML", "RMW", "CMA"], "Fung-Hsieh 7": FH7}
CRISES = {"LTCM / Russie (août-sept. 1998)": ("1998-08", "1998-09"), "Bulle internet (avr. 2000-sept. 2002)": ("2000-04", "2002-09"),
          "Crise financière (nov. 2007-févr. 2009)": ("2007-11", "2009-02"), "Dettes souveraines (mai-sept. 2011)": ("2011-05", "2011-09"),
          "Covid (févr.-mars 2020)": ("2020-02", "2020-03"), "Hausse des taux (2022)": ("2022-01", "2022-12")}


# ============================================================================ 1. DONNÉES
def telecharge(url, nom, agent="curl/8.5.0"):
    """Télécharge une fois, puis relit la copie locale (supprimer cache_v2 pour rafraîchir)."""
    f = CACHE / nom
    if not f.exists():
        for essai in range(4):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": agent})
                f.write_bytes(urllib.request.urlopen(req, timeout=60).read())
                break
            except Exception as e:
                if essai == 3:
                    raise RuntimeError(f"Téléchargement impossible : {nom} ({e})")
                time.sleep(3)
    return f.read_bytes()


def lit_barclay(f):
    """Tableau années x mois. Les mois estimés (texte avec *) sont exclus."""
    raw = pd.read_excel(f, header=None)
    titre = str(raw.iloc[0].dropna().iloc[0]).split("Historical Data")[0].strip()
    mois = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    h = next(i for i in raw.index if raw.loc[i].astype(str).str.strip().eq("Jan").any())
    cols = {c: mois.index(str(v).strip()) + 1 for c, v in raw.loc[h].items() if str(v).strip() in mois}
    d = {}
    for i in raw.index[raw.index > h]:
        an = pd.to_numeric(raw.loc[i, 0], errors="coerce")
        if pd.isna(an):
            break                      # fin du premier tableau (BTOP50 a ensuite un tableau de niveaux)
        for c, m in cols.items():
            v = raw.loc[i, c]
            if not pd.isna(v) and not isinstance(v, str):
                d[pd.Period(year=int(an), month=m, freq="M")] = float(v)
    return titre, pd.Series(d).sort_index()


def charge_indices():
    series = {}
    for f in ICI.rglob("*istorical_data.xls"):
        titre, s = lit_barclay(f)
        nom = CTA if titre.startswith("BTOP50") else INDICES.get(titre)
        if nom and (nom not in series or len(s) > len(series[nom])):
            series[nom] = s
    manquants = [n for n in INDICES.values() if n not in series]
    if manquants:
        raise SystemExit(f"Fichiers BarclayHedge manquants : {manquants}")
    return pd.DataFrame(series)[list(INDICES.values()) + [CTA]][DEBUT:FIN]


def lit_french(nom):
    z = zipfile.ZipFile(io.BytesIO(telecharge(f"https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/{nom}_CSV.zip", nom + ".zip")))
    lignes = z.read(z.namelist()[0]).decode("latin1").splitlines()
    h = next(i for i, l in enumerate(lignes) if l.startswith(","))
    corps = []
    for l in lignes[h + 1:]:
        if not re.match(r"^\s*\d{6}\s*,", l):
            break
        corps.append(l)
    df = pd.read_csv(io.StringIO("\n".join([lignes[h]] + corps)), index_col=0)
    df.index = pd.PeriodIndex([f"{i // 100}-{i % 100:02d}" for i in df.index.astype(int)], freq="M")
    df.columns = [c.strip() for c in df.columns]
    return df.replace([-99.99, -999], np.nan) / 100


def lit_bloomberg():
    """Lit bloomberg_prix.xlsx (deux colonnes, date et valeur, par ticker). Renvoie {} si le fichier est absent."""
    f = ICI / "bloomberg_prix.xlsx"
    if not f.exists():
        return {}
    raw, sortie = pd.read_excel(f, sheet_name="Prix", header=None), {}
    lig = next(i for i in raw.index if raw.loc[i].astype(str).str.contains("US Equity").any())
    for c in raw.columns:
        nom = str(raw.loc[lig, c])
        if "US Equity" in nom:
            d = pd.DataFrame({"d": pd.to_datetime(raw.loc[lig + 2:, c], errors="coerce"), "v": pd.to_numeric(raw.loc[lig + 2:, c + 1], errors="coerce")}).dropna()
            if len(d) < 24:
                raise SystemExit(f"bloomberg_prix.xlsx : {nom} est vide ou trop court. Actualise les formules, enregistre, puis relance.")
            sortie[nom.split()[0]] = d.set_index("d").v.sort_index()
    return sortie


def prix(t, _cache={}):
    """Rendements mensuels, dividendes réinvestis : Bloomberg si le fichier est là, sinon Yahoo Finance."""
    if "bbg" not in _cache:
        _cache["bbg"] = lit_bloomberg()
        print("Source des fonds et des ETF :", "Bloomberg" if _cache["bbg"] else "Yahoo Finance")
    if _cache["bbg"]:
        s = _cache["bbg"][t]
    else:
        u = f"https://query1.finance.yahoo.com/v8/finance/chart/{t}?interval=1d&period1=820454400&period2={int(time.time())}&events=div"
        j = json.loads(telecharge(u, f"yahoo_{t}.json", "Mozilla/5.0"))["chart"]["result"][0]
        s = pd.Series(j["indicators"]["adjclose"][0]["adjclose"], index=pd.to_datetime(j["timestamp"], unit="s")).dropna()
    return s.groupby(s.index.to_period("M")).last().pct_change()


def charge_facteurs():
    f = lit_french("F-F_Research_Data_5_Factors_2x3").join(lit_french("F-F_Momentum_Factor"))
    f = f.rename(columns={"Mkt-RF": "MKT", "Mom": "MOM"})
    tf = pd.read_excel(io.BytesIO(telecharge("https://people.duke.edu/~dah7/DataLibrary/TF-FAC.xls", "TF-FAC.xls")), header=None).iloc[:, :6]
    tf.columns = ["d", "PTFSBD", "PTFSFX", "PTFSCOM", "PTFSIR", "PTFSSTK"]
    tf = tf[pd.to_numeric(tf.d, errors="coerce").notna()].astype(float)
    tf.index = pd.PeriodIndex([f"{int(d) // 100}-{int(d) % 100:02d}" for d in tf.d], freq="M")
    f = f.join(tf.drop(columns="d"))
    # Obligations et crédit en portefeuilles investissables, pour que l'alpha se lise en rendement
    tresor, hy, agg = prix("VFITX"), prix("VWEHX"), prix("VBMFX")
    f["TERM"], f["CRED"], f["AGG"] = tresor - f.RF, hy - tresor, agg - f.RF
    # Définitions d'origine de Fung-Hsieh (variations de taux), pour la robustesse
    z = zipfile.ZipFile(io.BytesIO(telecharge("https://fred.stlouisfed.org/graph/fredgraph.csv?id=GS10,DGS10,DBAA&cosd=1996-01-01", "fred.zip")))
    tx = pd.read_csv(io.BytesIO(z.read("daily.csv")), na_values=["."], index_col=0, parse_dates=True)
    fin = tx.groupby(tx.index.to_period("M")).last()
    f["dY10"], f["dCS"] = fin.DGS10.diff() / 100, (fin.DBAA - fin.DGS10).diff() / 100
    return f[DEBUT:FIN]


# ============================================================================ 2. OUTILS
def reg(y, X, lag=NW):
    """MCO, erreurs de Newey-West, correction de petit échantillon, loi de Student."""
    d = pd.concat([y.rename("y"), X], axis=1).dropna()
    return sm.OLS(d.y, sm.add_constant(d.drop(columns="y"))).fit(cov_type="HAC", cov_kwds={"maxlags": lag, "use_correction": True}, use_t=True)


def alpha(y, X, lag=NW):
    m = reg(y, X, lag)
    ci = m.conf_int().loc["const"] * 1200
    return dict(a=m.params["const"] * 1200, t=m.tvalues["const"], p=m.pvalues["const"], bas=ci[0], haut=ci[1], r2=m.rsquared_adj, n=int(m.nobs))


def sharpe(x):
    return x.mean() / x.std() * np.sqrt(12)


def drawdown(r):
    w = (1 + r).cumprod()
    return (w / np.maximum(w.cummax(), 1) - 1).min() * 100


def interactions(X, date):
    D = pd.Series((X.index >= pd.Period(date)).astype(float), index=X.index)
    Z = X.copy()
    Z["D"] = D
    for c in X:
        Z["D_" + c] = X[c] * D
    return Z


def delisse(r):
    """Getmansky, Lo et Makarov (2004) : MA(2), poids normalisés à 1."""
    m = ARIMA(r.values, order=(0, 0, 2), trend="c", enforce_invertibility=False).fit()
    th = np.r_[1, m.params[1:3]]
    th = th / th.sum()
    z, x = r.values - r.mean(), np.zeros(len(r))
    for t in range(len(r)):
        x[t] = (z[t] - sum(th[j] * x[t - j] for j in (1, 2) if t >= j)) / th[0]
    return pd.Series(x + r.mean(), index=r.index), th[0]


def blocs(rng, n, L=6):
    return ((rng.integers(0, n, n // L + 1)[:, None] + np.arange(L)) % n).ravel()[:n]


def wald_max(y, X, dates, L=NW):
    """Plus grande statistique de Wald (Newey-West) d'un saut de l'alpha, sur toutes les dates candidates."""
    best = (-1.0, None)
    for t0 in dates:
        Z = np.column_stack([X, (np.arange(len(y)) >= t0).astype(float)])
        inv = np.linalg.inv(Z.T @ Z)
        b = inv @ Z.T @ y
        g = Z * (y - Z @ b)[:, None]
        S = g.T @ g
        for l in range(1, L + 1):
            G = g[l:].T @ g[:-l]
            S += (1 - l / (L + 1)) * (G + G.T)
        w = b[-1] ** 2 / (inv @ S @ inv)[-1, -1]
        if w > best[0]:
            best = (w, t0)
    return best


# ============================================================================ 3. CALCULS
def calcule():
    HF, F = charge_indices(), charge_facteurs()
    strat = list(INDICES.values())
    EX = HF.sub(F.RF, axis=0)
    ETF = pd.DataFrame({t: prix(t) for t, _ in PAIRES}).reindex(F.index)
    avant = str(pd.Period(RUPTURE) - 1)
    PER = {"1997-2026": (DEBUT, FIN), "1997-2008": (DEBUT, avant), "2009-2026": (RUPTURE, FIN)}
    P1, P2 = slice(DEBUT, avant), slice(RUPTURE, FIN)
    R = {}

    # --- statistiques descriptives
    l = []
    for p, (s, e) in PER.items():
        for k in strat:
            r, x = HF[k][s:e], EX[k][s:e]
            l.append({"Période": p, "Stratégie": k, "Rendement annualisé (%)": ((1 + r).prod() ** (12 / len(r)) - 1) * 100,
                      "Volatilité (%)": r.std() * 12 ** .5 * 100, "Sharpe": sharpe(x), "Perte maximale (%)": drawdown(r),
                      "Autocorrélation": r.autocorr(1), "Skewness": r.skew(), "Kurtosis (excès)": r.kurt(), "Mois": len(r)})
    R["Statistiques"] = pd.DataFrame(l)

    # --- alphas par modèle et par période, correction de Holm entre les 7 stratégies
    l = []
    for p, (s, e) in PER.items():
        for mn, c in MODELES.items():
            bloc = [dict(Période=p, Modèle=mn, Stratégie=k, **alpha(EX[k][s:e], F[c][s:e])) for k in strat]
            for b, h in zip(bloc, multipletests([b["p"] for b in bloc], method="holm")[1]):
                b["p_holm"] = h
            l += bloc
    A = pd.DataFrame(l)
    R["Alphas"] = A

    # --- expositions du modèle de référence
    l = []
    for p in ("1997-2008", "2009-2026"):
        for k in strat:
            m = reg(EX[k][slice(*PER[p])], F[FH7][slice(*PER[p])])
            l.append({"Période": p, "Stratégie": k, **{f"b {c}": m.params[c] for c in FH7}, **{f"t {c}": m.tvalues[c] for c in FH7}, "R² ajusté": m.rsquared_adj})
    R["Expositions FH7"] = pd.DataFrame(l)

    # --- rupture : date connue, puis inconnue
    l = []
    for k in strat:
        m = reg(EX[k], interactions(F[FH7], RUPTURE))
        l.append({"Stratégie": k, "Écart d'alpha (pts)": m.params["D"] * 1200, "t": m.tvalues["D"], "p": m.pvalues["D"]})
    B = pd.DataFrame(l)
    B["p_holm"] = multipletests(B.p, method="holm")[1]
    T, X = len(F), np.column_stack([np.ones(len(F)), F[FH7].values])
    dates = range(int(.2 * T), int(.8 * T), 3)
    rng = np.random.default_rng(GRAINE)
    sup = []
    for k in strat:
        y = EX[k].values
        w, t0 = wald_max(y, X, dates)
        aj = X @ np.linalg.lstsq(X, y, rcond=None)[0]
        nul = [wald_max(aj + (y - aj) * np.repeat(rng.choice([-1, 1], T // 6 + 1), 6)[:T], X, dates)[0] for _ in range(N_BOOT_RUPTURE)]
        sup.append((w, str(F.index[t0]), (1 + sum(v >= w for v in nul)) / (N_BOOT_RUPTURE + 1)))
    B[["sup-Wald", "Date la plus marquée", "p bootstrap"]] = pd.DataFrame(sup)
    R["Rupture"] = B

    # --- la même rupture de janvier 2009 avec chaque modèle
    l = []
    for mn, c in MODELES.items():
        bloc = []
        for k in strat:
            m = reg(EX[k], interactions(F[c], RUPTURE))
            bloc.append({"Modèle": mn, "Stratégie": k, "Écart d'alpha (pts)": m.params["D"] * 1200, "t": m.tvalues["D"], "p": m.pvalues["D"]})
        for b, h in zip(bloc, multipletests([b["p"] for b in bloc], method="holm")[1]):
            b["p_holm"] = h
        l += bloc
    R["Rupture par modèle"] = pd.DataFrame(l)

    # --- robustesse, 2009-2026 et 1997-2008
    FL = F[FH7].copy()
    for j in (1, 2):
        for c in ("MKT", "CRED"):
            FL[f"{c}_{j}"] = F[c].shift(j)
    variantes = {"Référence (Fung-Hsieh 7)": F[FH7], "Bêtas retardés (marché, crédit)": FL,
                 "Fama-French 5 + taux + crédit": F[["MKT", "SMB", "HML", "RMW", "CMA", "TERM", "CRED"]],
                 "Fama-French 5 + momentum + taux + crédit": F[["MKT", "SMB", "HML", "RMW", "CMA", "MOM", "TERM", "CRED"]],
                 "Fung-Hsieh d'origine (variations de taux)": F[["MKT", "SMB", "dY10", "dCS", "PTFSBD", "PTFSFX", "PTFSCOM"]]}
    l = []
    for p, sl in (("1997-2008", P1), ("2009-2026", P2)):
        for k in strat:
            for v, Z in variantes.items():
                l.append(dict(Période=p, Stratégie=k, Variante=v, **alpha(EX[k][sl], Z[sl])))
            u, th0 = delisse(HF[k][sl])
            l.append(dict(Période=p, Stratégie=k, Variante="Rendements délissés (MA2)", **alpha(u - F.RF[sl], F[FH7][sl]), theta0=th0))
    for a, b in (("2009-01", "2017-12"), ("2018-01", FIN)):
        for k in strat:
            l.append(dict(Période=f"{a[:4]}-{b[:4]}", Stratégie=k, Variante="Référence (Fung-Hsieh 7)", **alpha(EX[k][a:b], F[FH7][a:b])))
    R["Robustesse"] = pd.DataFrame(l)

    l = []
    for k in strat:
        m = reg(EX[k][P2], interactions(F[FH7][P2], "2018-01"))
        l.append({"Stratégie": k, "Écart 2018-2026 moins 2009-2017 (pts)": m.params["D"] * 1200, "t": m.tvalues["D"], "p": m.pvalues["D"]})
    R["Écart avant-après 2018"] = pd.DataFrame(l)

    # --- alpha glissant
    l = []
    for k in strat:
        for i in range(FENETRE, T + 1):
            w = F.index[i - FENETRE:i]
            q = alpha(EX[k][w], F.loc[w, FH7])
            l.append({"Fin de fenêtre": str(w[-1]), "Stratégie": k, "alpha": q["a"], "bas": q["bas"], "haut": q["haut"]})
    R["Alpha glissant"] = pd.DataFrame(l)

    # --- investisseur 60/40
    b64 = .6 * F.MKT + .4 * F.AGG
    rng, l = np.random.default_rng(GRAINE), []
    for p, (s, e) in PER.items():
        b = b64[s:e]
        for k in strat:
            y = EX[k][s:e]
            mix = (1 - POIDS_HF) * b + POIDS_HF * y
            q = alpha(y, b.rename("B").to_frame())
            d, g = np.column_stack([b, y]), []
            for _ in range(N_BOOT):
                z = d[blocs(rng, len(d))]
                f = lambda v: v.mean() / v.std(ddof=1) * 12 ** .5
                g.append(f((1 - POIDS_HF) * z[:, 0] + POIDS_HF * z[:, 1]) - f(z[:, 0]))
            bas, haut = np.percentile(g, [2.5, 97.5])
            l.append({"Période": p, "Stratégie": k, "Corrélation au 60/40": np.corrcoef(y, b)[0, 1], "Alpha contre 60/40 (%)": q["a"], "t": q["t"],
                      "Sharpe 60/40": sharpe(b), "Sharpe avec 20 % HF": sharpe(mix), "Gain de Sharpe": sharpe(mix) - sharpe(b), "bas": bas, "haut": haut,
                      "Volatilité 60/40 (%)": b.std() * 12 ** .5 * 100, "Volatilité avec 20 % HF (%)": mix.std() * 12 ** .5 * 100,
                      "Écart de rendement (pts)": (mix.mean() - b.mean()) * 1200,
                      "Perte max. 60/40 (%)": drawdown(b + F.RF[s:e]), "Perte max. avec 20 % HF (%)": drawdown(mix + F.RF[s:e])})
    R["Investisseur 60-40"] = pd.DataFrame(l)

    # --- ETF contre indice, sur la même fenêtre
    l = []
    for t, k in PAIRES:
        r = ETF[t].dropna()
        w = r.index
        e, i, d = alpha(r - F.RF[w], F.loc[w, FH7]), alpha(EX[k][w], F.loc[w, FH7]), alpha(HF[k][w] - r, F.loc[w, FH7])
        l.append({"ETF": t, "Indice": k, "Depuis": str(w[0]), "Mois": len(w), "Corrélation": np.corrcoef(r, HF[k][w])[0, 1],
                  "Alpha ETF": e["a"], "ETF bas": e["bas"], "ETF haut": e["haut"], "t ETF": e["t"], "Alpha indice": i["a"], "Indice bas": i["bas"],
                  "Indice haut": i["haut"], "t indice": i["t"], "Écart": d["a"], "t écart": d["t"], "p écart": d["p"]})
    R["ETF contre indices"] = pd.DataFrame(l)

    # --- crises
    ref = HF[strat].copy()
    ref["Actions américaines"], ref["Portefeuille 60/40"] = F.MKT + F.RF, b64 + F.RF
    R["Crises"] = pd.DataFrame({c: ((1 + ref[a:b]).prod() - 1) * 100 for c, (a, b) in CRISES.items()}).rename_axis("Série").reset_index()
    R["Données"] = HF.join(F).join(ETF).rename_axis("Mois").reset_index().astype({"Mois": str})
    return R


# ============================================================================ 4. GRAPHIQUES
MARINE, GRIS, ENCRE = "#1c2b46", "#8a93a3", "#131c2c"


def style():
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 11, "axes.titlelocation": "left", "axes.labelsize": 10,
                         "xtick.labelsize": 9, "ytick.labelsize": 10, "legend.fontsize": 9, "axes.spines.top": False, "axes.spines.right": False,
                         "legend.frameon": False, "savefig.dpi": 200, "axes.edgecolor": "#5a6372", "text.color": ENCRE})


def foret(ax, noms, series, xlabel):
    """Un point et son intervalle à 95 % par ligne ; series = [(libellé, valeurs, bas, haut, couleur, marqueur, plein)]."""
    y = np.arange(len(noms))[::-1]
    for j, (lab, v, b, h, c, mk, plein) in enumerate(series):
        dy = y + (.17 if j == 0 else -.17)
        ax.hlines(dy, b, h, color=c, lw=1.6, zorder=2)
        ax.plot(v, dy, mk, color=c, mfc=c if plein else "white", mew=1.6, ms=7, label=lab, zorder=3)
    ax.axvline(0, color=ENCRE, lw=.9, zorder=1)
    ax.set_yticks(y, noms)
    ax.set_ylim(-.6, len(noms) - .4)
    ax.grid(axis="x", color="#e3e6ea", lw=.8, zorder=0)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", length=0)
    ax.set_xlabel(xlabel)
    pas = 0 if ax.get_xlim()[1] - ax.get_xlim()[0] > 2 else 2
    if pas == 0:
        ax.xaxis.set_major_locator(plt.MaxNLocator(integer=True))
    ax.xaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:.{pas}f}".replace(".", ",").replace("-", "\u2212")))


def graphiques(R):
    style()
    figs = {}
    A = R["Alphas"][R["Alphas"].Modèle == "Fung-Hsieh 7"].set_index(["Période", "Stratégie"])
    ordre = A.loc["2009-2026"].sort_values("a", ascending=False).index.tolist()
    a1, a2 = A.loc["1997-2008"].loc[ordre], A.loc["2009-2026"].loc[ordre]

    fig, ax = plt.subplots(figsize=(6.5, 4.3), layout="constrained")
    foret(ax, ordre, [("1997-2008", a1.a, a1.bas, a1.haut, GRIS, "o", False), ("2009-2026", a2.a, a2.bas, a2.haut, MARINE, "o", True)],
          "Alpha annualisé, modèle Fung-Hsieh à 7 facteurs (%), IC à 95 %")
    ax.set_title("Après 2008, l'alpha recule dans toutes les stratégies")
    fig.legend(loc="outside lower center", ncols=2)
    figs["fig1_alpha_avant_apres"] = fig

    G = R["Alpha glissant"]
    fig, axs = plt.subplots(3, 1, figsize=(6.5, 6), sharex=True, sharey=True, layout="constrained")
    for ax, k in zip(axs, ["Hedge Fund Index", "Equity Market Neutral", "Merger Arbitrage"]):
        g = G[G.Stratégie == k]
        x = pd.PeriodIndex(g["Fin de fenêtre"], freq="M").to_timestamp()
        ax.fill_between(x, g.bas, g.haut, color=MARINE, alpha=.16, lw=0)
        ax.plot(x, g.alpha, color=MARINE, lw=1.8)
        ax.axhline(0, color=ENCRE, lw=.9)
        ax.grid(axis="y", color="#e3e6ea", lw=.8)
        ax.set_title(k)
        ax.set_ylabel("Alpha (%/an)")
    axs[-1].set_xlabel("Fin de la fenêtre de 60 mois")
    figs["fig2_alpha_glissant"] = fig

    I = R["Investisseur 60-40"].set_index(["Période", "Stratégie"])
    i1, i2 = I.loc["1997-2008"].loc[ordre], I.loc["2009-2026"].loc[ordre]
    fig, ax = plt.subplots(figsize=(6.5, 4.3), layout="constrained")
    foret(ax, ordre, [("1997-2008", i1["Gain de Sharpe"], i1.bas, i1.haut, GRIS, "o", False), ("2009-2026", i2["Gain de Sharpe"], i2.bas, i2.haut, MARINE, "o", True)],
          "Variation du ratio de Sharpe avec 20 % de hedge funds, IC à 95 %")
    ax.set_title("Le gain apporté à un 60/40 est devenu très faible")
    fig.legend(loc="outside lower center", ncols=2)
    figs["fig3_gain_sharpe_60_40"] = fig

    E = R["ETF contre indices"]
    fig, ax = plt.subplots(figsize=(6.5, 3.7), layout="constrained")
    foret(ax, [f"{e} / {i}" for e, i in zip(E.ETF, E.Indice)],
          [("Indice de hedge funds", E["Alpha indice"], E["Indice bas"], E["Indice haut"], GRIS, "o", False), ("ETF", E["Alpha ETF"], E["ETF bas"], E["ETF haut"], MARINE, "s", True)],
          "Alpha annualisé depuis le lancement de l'ETF (%), IC à 95 %")
    ax.set_title("QAI et HDG détruisent de la valeur face à leurs facteurs")
    fig.legend(loc="outside lower center", ncols=2)
    figs["fig4_etf_contre_indices"] = fig
    return figs


# ============================================================================ 5. EXPORT
LISEZ_MOI = [
    ("Étude", "Les hedge funds créent-ils encore de l'alpha ? Version 2, décembre 2026"),
    ("Période", f"{DEBUT} à {FIN}, rendements mensuels nets de frais ; mois estimés par BarclayHedge exclus"),
    ("a, bas, haut", "Alpha annualisé en % (alpha mensuel x 12) et bornes de l'intervalle de confiance à 95 %"),
    ("t, p", f"Newey-West, {NW} retards, loi de Student"), ("p_holm", "p-value corrigée pour 7 stratégies testées ensemble (Holm)"),
    ("MKT, SMB, HML, RMW, CMA, MOM, RF", "Kenneth French Data Library"),
    ("TERM", "Vanguard Intermediate-Term Treasury (VFITX) moins taux sans risque"), ("CRED", "Vanguard High-Yield Corporate (VWEHX) moins VFITX"),
    ("AGG", "Vanguard Total Bond Market (VBMFX) moins taux sans risque ; 40 % du portefeuille 60/40"),
    ("PTFSBD, PTFSFX, PTFSCOM", "Fung et Hsieh (RFS, 2001), https://people.duke.edu/~dah7/DataLibrary/TF-FAC.xls"),
    ("dY10, dCS", "FRED : variation du taux 10 ans (DGS10) et de l'écart Baa moins 10 ans (DBAA)"),
    ("QAI, HDG, MNA, FTLS, DBMF, VFITX, VWEHX, VBMFX", "Bloomberg (indice de rendement total)" if (ICI / "bloomberg_prix.xlsx").exists() else "Yahoo Finance, cours ajustés des dividendes"),
    ("Données Barclay", "Usage personnel : ne pas republier les séries mensuelles")]


def exporte(R):
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    with pd.ExcelWriter(OUT / "resultats_hedge_funds_v2.xlsx", engine="openpyxl") as xw:
        pd.DataFrame(LISEZ_MOI, columns=["Élément", "Définition"]).to_excel(xw, sheet_name="Lisez-moi", index=False)
        for nom, df in R.items():
            df.to_excel(xw, sheet_name=nom[:31], index=False)
        for ws in xw.book.worksheets:
            ws.freeze_panes = "A2"
            for c in ws[1]:
                c.font, c.fill = Font(name="Calibri", bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1C2B46")
            for j, col in enumerate(ws.iter_cols(), 1):
                for c in col[1:]:
                    if isinstance(c.value, float):
                        c.number_format = "0.0000" if ws.title == "Données" else "0.000" if str(col[0].value).startswith("p") else "0.00"
                long = max(len(str(col[0].value)), *(len(c.value) for c in col[1:] if isinstance(c.value, str)), 6)
                ws.column_dimensions[get_column_letter(j)].width = min(long + 3, 95)


def main():
    OUT.mkdir(exist_ok=True)
    CACHE.mkdir(exist_ok=True)
    R = calcule()
    exporte(R)
    figs = graphiques(R)
    for nom, fig in figs.items():
        fig.savefig(OUT / f"{nom}.png")
    a = R["Alphas"][R["Alphas"].Modèle == "Fung-Hsieh 7"].pivot(index="Stratégie", columns="Période", values=["a", "t", "p_holm"])
    print(a.round(2).to_string())
    print("Résultats dans", OUT)
    return R, figs


if __name__ == "__main__":
    R, figs = main()
    plt.show()
