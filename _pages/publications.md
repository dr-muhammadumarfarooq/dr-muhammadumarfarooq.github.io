---
layout: page
permalink: /publications/
title: Publications
description: Journal articles, conference papers, and current research.
nav: true
nav_order: 10
---

{% if site.data.citations.metadata.last_updated %}
Citation counts reflect the Google Scholar snapshot from {{ site.data.citations.metadata.last_updated | date: "%B %-d, %Y" }}.
{% endif %}
For current counts, visit my [Google Scholar profile](https://scholar.google.com/citations?user=tLdOQQgAAAAJ&hl=en).

<div class="publications">
  {% include bib_search.liquid %}
  {% bibliography %}
</div>
