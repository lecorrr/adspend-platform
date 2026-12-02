select
    day,
    currency,
    uah_per_unit
from {{ source('landing', 'landing_fx_rate') }}
