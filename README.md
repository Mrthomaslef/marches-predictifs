<img src="assets/icon.svg" width="64" height="64" alt="">

# Marchés Prédictifs — Agrégateur

Probabilités estimées des grands événements (géopolitique, élections, France, économie/Fed, IA, science…)
agrégées depuis **Polymarket**, **Kalshi** et **Manifold**.

- Site : https://mrthomaslef.github.io/marches-predictifs/
- Données : `scripts/build_data.py` (API publiques, sans clé) → `data/markets.json` + `data/embedded_data.js` (hors-ligne)
- Actualisation automatique toutes les heures via GitHub Actions.

```bash
python3 scripts/build_data.py   # régénérer localement
```

Sites existants équivalents : [Metaforecast](https://metaforecast.org) (agrégateur multi-plateformes),
[Polymarket](https://polymarket.com), [Kalshi](https://kalshi.com), [Metaculus](https://www.metaculus.com).
