select
    client_id,
    platform,
    account_id,
    campaign_id,
    campaign_name,
    day,
    {{ month_start('day') }} as month,
    currency,
    impressions,
    clicks,
    conversions,
    spend_micros,
    conversion_value_micros,
    {{ micros_to_units('spend_micros') }} as spend,
    {{ micros_to_units('conversion_value_micros') }} as conversion_value
from {{ source('landing', 'landing_campaign_day') }}
