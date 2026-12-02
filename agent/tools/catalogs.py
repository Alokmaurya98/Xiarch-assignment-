"""Curated public dataset catalogs for World Bank Indicators and Our World in Data.

Neither World Bank nor OWID exposes a verified keyword-search API, so dataset_search
matches query terms against this verified catalog and always fetches live data via dataset_fetch.
Every indicator code and grapher slug listed here was verified live before inclusion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent.schemas import DatasetCandidate

_WORD_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class CatalogEntry:
    """Metadata for a verified World Bank indicator or OWID grapher dataset."""

    source: str
    identifier: str
    title: str
    description: str
    url: str
    format: str
    license: str
    keywords: tuple[str, ...]


WORLD_BANK_CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        source="worldbank",
        identifier="SP.POP.TOTL",
        title="Population, total (World Bank)",
        description="Total population by country and year from World Bank Open Data.",
        url="https://api.worldbank.org/v2/country/all/indicator/SP.POP.TOTL?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY-4.0",
        keywords=("population", "demographic", "demographics", "people", "countries", "growth"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="NY.GDP.MKTP.CD",
        title="GDP (current US$) (World Bank)",
        description="Gross domestic product in current US dollars across countries and years.",
        url="https://api.worldbank.org/v2/country/all/indicator/NY.GDP.MKTP.CD?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY-4.0",
        keywords=("gdp", "economy", "economic", "gross", "domestic", "product", "income"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="NY.GDP.PCAP.CD",
        title="GDP per capita (current US$) (World Bank)",
        description="Gross domestic product divided by midyear population in current US dollars.",
        url="https://api.worldbank.org/v2/country/all/indicator/NY.GDP.PCAP.CD?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY-4.0",
        keywords=("gdp", "capita", "income", "wealth", "economy", "economic", "growth"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="SP.DYN.LE00.IN",
        title="Life expectancy at birth, total (years) (World Bank)",
        description=(
            "Average number of years a newborn infant would live under current mortality patterns."
        ),
        url="https://api.worldbank.org/v2/country/all/indicator/SP.DYN.LE00.IN?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY-4.0",
        keywords=("life", "expectancy", "longevity", "health", "mortality", "age", "years"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="EG.FEC.RNEW.ZS",
        title="Renewable energy consumption (% of total final energy consumption) (World Bank)",
        description="Share of renewable energy in total final energy consumption by country.",
        url="https://api.worldbank.org/v2/country/all/indicator/EG.FEC.RNEW.ZS?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY-4.0",
        keywords=("renewable", "energy", "clean", "solar", "wind", "climate", "emissions"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="SL.UEM.TOTL.ZS",
        title="Unemployment, total (% of total labor force) (World Bank)",
        description="Share of the labor force that is without work but available for employment.",
        url="https://api.worldbank.org/v2/country/all/indicator/SL.UEM.TOTL.ZS?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY 4.0",
        keywords=("unemployment", "jobs", "labor", "workforce", "employment", "economy"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="IT.NET.USER.ZS",
        title="Individuals using the Internet (% of population) (World Bank)",
        description="Share of population using the Internet across countries and years.",
        url="https://api.worldbank.org/v2/country/all/indicator/IT.NET.USER.ZS?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY 4.0",
        keywords=("internet", "digital", "connectivity", "broadband", "technology", "users"),
    ),
    CatalogEntry(
        source="worldbank",
        identifier="SH.XPD.CHEX.GD.ZS",
        title="Current health expenditure (% of GDP) (World Bank)",
        description="Level of current health expenditure expressed as a percentage of GDP.",
        url="https://api.worldbank.org/v2/country/all/indicator/SH.XPD.CHEX.GD.ZS?format=json&per_page=1000&page=1",
        format="json",
        license="CC BY 4.0",
        keywords=("health", "healthcare", "expenditure", "medical", "spending", "gdp"),
    ),
)


OWID_CATALOG: tuple[CatalogEntry, ...] = (
    CatalogEntry(
        source="owid",
        identifier="annual-co2-emissions-per-country",
        title="Annual CO2 emissions by country (Our World in Data)",
        description="Annual carbon dioxide emissions from fossil fuels and industry in tonnes.",
        url="https://ourworldindata.org/grapher/annual-co2-emissions-per-country.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("co2", "carbon", "emissions", "climate", "fossil", "greenhouse", "country"),
    ),
    CatalogEntry(
        source="owid",
        identifier="co-emissions-per-capita",
        title="CO2 emissions per capita (Our World in Data)",
        description=(
            "Per-person carbon dioxide emissions from fossil fuels and industry by country."
        ),
        url="https://ourworldindata.org/grapher/co-emissions-per-capita.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("co2", "carbon", "emissions", "capita", "climate", "footprint"),
    ),
    CatalogEntry(
        source="owid",
        identifier="cumulative-co2-emissions",
        title="Cumulative CO2 emissions (Our World in Data)",
        description="Historical cumulative carbon dioxide emissions by country and region.",
        url="https://ourworldindata.org/grapher/cumulative-co2-emissions.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("co2", "cumulative", "carbon", "emissions", "historical", "climate"),
    ),
    CatalogEntry(
        source="owid",
        identifier="co2-emissions-transport",
        title="CO2 emissions from transport (Our World in Data)",
        description="Carbon dioxide emissions specifically from the transportation sector.",
        url="https://ourworldindata.org/grapher/co2-emissions-transport.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("co2", "transport", "transportation", "emissions", "vehicles", "carbon"),
    ),
    CatalogEntry(
        source="owid",
        identifier="share-of-cumulative-co2",
        title="Share of global cumulative CO2 emissions (Our World in Data)",
        description="Each country's percentage share of cumulative global CO2 emissions.",
        url="https://ourworldindata.org/grapher/share-of-cumulative-co2.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("co2", "share", "cumulative", "global", "emissions", "carbon"),
    ),
    CatalogEntry(
        source="owid",
        identifier="life-expectancy",
        title="Life expectancy at birth (Our World in Data)",
        description="Historical and modern life expectancy at birth across countries.",
        url="https://ourworldindata.org/grapher/life-expectancy.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("life", "expectancy", "longevity", "health", "mortality", "years"),
    ),
    CatalogEntry(
        source="owid",
        identifier="gdp-per-capita-worldbank",
        title="GDP per capita (World Bank via Our World in Data)",
        description="GDP per capita adjusted for inflation and purchasing power across countries.",
        url="https://ourworldindata.org/grapher/gdp-per-capita-worldbank.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("gdp", "capita", "income", "economy", "wealth", "economic"),
    ),
    CatalogEntry(
        source="owid",
        identifier="life-expectancy-vs-gdp-per-capita",
        title="Life expectancy vs. GDP per capita (Our World in Data)",
        description="Combined panel of life expectancy, GDP per capita, and population by country.",
        url="https://ourworldindata.org/grapher/life-expectancy-vs-gdp-per-capita.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=(
            "life",
            "expectancy",
            "gdp",
            "capita",
            "health",
            "wealth",
            "income",
            "population",
        ),
    ),
    CatalogEntry(
        source="owid",
        identifier="population",
        title="Population (Our World in Data)",
        description="Long-run and modern population counts by country and world region.",
        url="https://ourworldindata.org/grapher/population.csv?v=1&csvType=full&useColumnShortNames=false",
        format="csv",
        license="CC BY 4.0",
        keywords=("population", "demographic", "growth", "people", "countries"),
    ),
)


def tokenize(text: str) -> set[str]:
    """Extract lowercase alphanumeric tokens from text."""
    return set(_WORD_RE.findall(text.lower()))


def match_catalog(entries: tuple[CatalogEntry, ...], query: str) -> list[DatasetCandidate]:
    """Return DatasetCandidates from a curated catalog matching the query tokens."""
    q_tokens = tokenize(query)
    if not q_tokens:
        return []
    matches: list[DatasetCandidate] = []
    for entry in entries:
        entry_tokens = set(entry.keywords) | tokenize(entry.title) | tokenize(entry.description)
        overlap = len(q_tokens & entry_tokens)
        if overlap == 0:
            continue
        coverage = overlap / len(q_tokens)
        fmt_bonus = 3.0 if entry.format == "csv" else 2.0
        src_bonus = 0.5 if entry.source == "owid" else 0.4
        score = round(coverage * 10.0 + fmt_bonus + src_bonus, 3)
        matches.append(
            DatasetCandidate(
                source=entry.source,
                title=entry.title,
                url=entry.url,
                format=entry.format,
                description=entry.description,
                license=entry.license,
                score=score,
                metadata={"identifier": entry.identifier, "curated": True},
            )
        )
    return matches
