{#
  One row: the day the build is as of, and the last complete day before it, which the monthly
  reports and the pacing run through. The assistant's tools read it to say how far the data goes.
#}
select
    {{ as_of_date() }} as as_of,
    {{ days_before(as_of_date(), 1) }} as through_day
