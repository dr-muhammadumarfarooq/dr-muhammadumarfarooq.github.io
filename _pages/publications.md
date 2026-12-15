---
layout: page
permalink: /publications/
title: Publications
description: Journal articles, conference papers, and current research.
nav: true
nav_order: 10
---

{% assign scholar_date = site.data.citations.metadata.last_updated %}
{% assign crossref_date = site.data.crossref_citations.metadata.last_updated %}
{% if scholar_date %}
[Google Scholar](https://scholar.google.com/citations?user=tLdOQQgAAAAJ&hl=en) counts were last verified on {{ scholar_date | date: "%B %-d, %Y" }}.
{% endif %}
{% if crossref_date and crossref_date > scholar_date %}
[Crossref](https://www.crossref.org/documentation/cited-by/) counts were checked on {{ crossref_date | date: "%B %-d, %Y" }} for papers with DOIs.
The two services index different sources, so their counts can differ.
{% endif %}

<div class="publications">
  {% include bib_search.liquid %}
  {% bibliography %}
</div>
