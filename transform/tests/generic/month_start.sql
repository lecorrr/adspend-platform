{# Values that are not the first day of their month. #}
{% test month_start(model, column_name) %}
select {{ column_name }}
from {{ model }}
where {{ column_name }} != {{ month_start(column_name) }}
{% endtest %}
