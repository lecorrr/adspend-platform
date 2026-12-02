{#
  The reporting metrics, defined once for every grain. Money is summed unrounded and rounded at
  the end; ratios are of sums, never sums of ratios.
#}
{% macro report_metrics() -%}
    sum(impressions) as impressions,
    sum(clicks) as clicks,
    sum(conversions) as conversions,
    round(sum(spend_uah), 2) as spend_uah,
    round(sum(conversion_value_uah), 2) as conversion_value_uah,
    {{ safe_divide('sum(clicks)', 'sum(impressions)') }} as ctr,
    round({{ safe_divide('sum(spend_uah)', 'sum(clicks)') }}, 2) as cpc_uah,
    round({{ safe_divide('sum(spend_uah)', 'sum(conversions)') }}, 2) as cost_per_conversion_uah,
    round({{ safe_divide('sum(conversion_value_uah)', 'sum(spend_uah)') }}, 2) as roas
{%- endmacro %}
