INSERT INTO athletes (athlete_id, name)
SELECT n, 'Demo Athlete ' || lpad(n::text, 2, '0')
FROM generate_series(1, 12) AS n;
