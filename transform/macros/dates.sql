{#
  Dates through dbt's cross-database macros, cast back to DATE: on DuckDB date_trunc and
  interval arithmetic return timestamps, and on BigQuery they go through TIMESTAMP and DATETIME.
#}
{% macro month_start(day) -%}
  cast({{ dbt.date_trunc('month', day) }} as date)
{%- endmacro %}

{% macro days_before(day, days) -%}
  cast({{ dbt.dateadd('day', -days, day) }} as date)
{%- endmacro %}

{# The `as_of` var as a date, or today; the var is checked so it cannot carry SQL. #}
{% macro as_of_date() -%}
  {%- set as_of = var('as_of', none) -%}
  {%- if as_of is none -%}
    current_date
  {%- elif modules.re.fullmatch('[0-9]{4}-[0-9]{2}-[0-9]{2}', as_of | string) -%}
    cast('{{ as_of }}' as date)
  {%- else -%}
    {{ exceptions.raise_compiler_error("as_of must be a date, YYYY-MM-DD, got " ~ as_of) }}
  {%- endif -%}
{%- endmacro %}
