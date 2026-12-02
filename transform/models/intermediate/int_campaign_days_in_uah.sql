-- A left join: a day without a rate keeps its spend and gets a null amount in hryvnias, which
-- the not_null test on spend_uah reports, instead of the row silently dropping out.
select
    days.client_id,
    days.platform,
    days.account_id,
    days.campaign_id,
    days.campaign_name,
    days.day,
    days.month,
    days.currency,
    days.impressions,
    days.clicks,
    days.conversions,
    days.spend_micros,
    days.conversion_value_micros,
    days.spend,
    days.conversion_value,
    rates.uah_per_unit,
    days.spend * rates.uah_per_unit as spend_uah,
    days.conversion_value * rates.uah_per_unit as conversion_value_uah
from {{ ref('stg_campaign_days') }} as days
left join {{ ref('stg_fx_rates') }} as rates
    on rates.day = days.day
    and rates.currency = days.currency
