-- Each client's spend this month against its budget, through the last complete day. On the
-- first of a month that is the previous month's last day, so it reports how that month ended.
with period as (
    select
        through_day,
        {{ month_start('through_day') }} as month,
        extract(day from through_day) as days_elapsed,
        extract(day from {{ dbt.last_day('through_day', 'month') }}) as days_in_month
    from (select {{ days_before(as_of_date(), 1) }} as through_day) as as_of
),

spend as (
    select
        days.client_id,
        sum(days.spend_uah) as spend_to_date_uah
    from {{ ref('fct_campaign_days') }} as days
    cross join period
    where days.day between period.month and period.through_day
    group by days.client_id
),

budgets as (
    select
        budgets.client_id,
        budgets.budget_uah
    from {{ ref('stg_budgets') }} as budgets
    cross join period
    where budgets.month = period.month
),

clients as (
    select distinct client_id
    from (
        select client_id from spend
        union all
        select client_id from budgets
    ) as both_sides
),

paced as (
    select
        clients.client_id,
        period.month,
        period.through_day,
        period.days_elapsed,
        period.days_in_month,
        budgets.budget_uah,
        coalesce(spend.spend_to_date_uah, 0) as spend_to_date_uah,
        budgets.budget_uah * period.days_elapsed / period.days_in_month as expected_to_date_uah
    from clients
    cross join period
    left join spend on spend.client_id = clients.client_id
    left join budgets on budgets.client_id = clients.client_id
)

select
    client_id,
    month,
    through_day,
    days_elapsed,
    days_in_month,
    budget_uah,
    round(spend_to_date_uah, 2) as spend_to_date_uah,
    round(expected_to_date_uah, 2) as expected_to_date_uah,
    round({{ safe_divide('spend_to_date_uah', 'expected_to_date_uah') }}, 3) as pacing,
    round(spend_to_date_uah * days_in_month / days_elapsed, 2) as projected_spend_uah,
    case
        when budget_uah is null then 'no_budget'
        when spend_to_date_uah < expected_to_date_uah * 0.9 then 'under'
        when spend_to_date_uah > expected_to_date_uah * 1.1 then 'over'
        else 'on_track'
    end as status
from paced
