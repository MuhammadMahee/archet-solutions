-- Allow Late alongside the existing attendance statuses, preserving saved records.
alter table public.attendance_records
  drop constraint attendance_records_status_check;
alter table public.attendance_records
  add constraint attendance_records_status_check
  check (status in ('present','absent','weekly_off','half_day','late'));
