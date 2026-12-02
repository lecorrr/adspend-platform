-- Amounts in currency units convert back to the landed micros without a remainder: the
-- conversion never went through a binary float.
select platform, account_id, campaign_id, day, spend_micros, spend
from {{ ref('stg_campaign_days') }}
where spend * 1000000 != spend_micros
    or conversion_value * 1000000 != conversion_value_micros
