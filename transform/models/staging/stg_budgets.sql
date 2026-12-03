select
    client_id,
    month,
    {{ micros_to_units('budget_micros') }} as budget_uah
from {{ source('landing', 'landing_budget') }}
