{#
  Integer micros as an exact decimal amount. Multiplying keeps it exact on both engines;
  dividing a decimal by an integer gives a binary float on DuckDB.
#}
{% macro micros_to_units(column) %}
  {{- return(adapter.dispatch('micros_to_units', 'adspend')(column)) -}}
{% endmacro %}

{% macro default__micros_to_units(column) -%}
  cast({{ column }} as decimal(38, 0)) * 0.000001
{%- endmacro %}

{% macro bigquery__micros_to_units(column) -%}
  cast({{ column }} as numeric) * numeric '0.000001'
{%- endmacro %}

{# A ratio, or null where the denominator is zero or missing. #}
{% macro safe_divide(numerator, denominator) -%}
  case when ({{ denominator }}) = 0 then null else ({{ numerator }}) / ({{ denominator }}) end
{%- endmacro %}
