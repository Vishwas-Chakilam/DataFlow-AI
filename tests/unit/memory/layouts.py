"""Labelled synthetic file layouts: the same report exported twice with changes, and unrelated reports. No real data."""

I, D, N, C, T, B = "identifier", "date", "number", "category", "text", "boolean"  # noqa: E741

# report -> (layout an earlier run saw, layout of a later file of the same report)
PAIRS = {
    "invoices": ([("invoice_id", I), ("issue_date", D), ("due_date", D), ("amount", N), ("region", C), ("paid_late", C)],
                 [("InvoiceNumber", I), ("Invoice Date", D), ("Payment Due", D), ("Total Amount", N), ("Sales Region", C), ("Late Payment", C), ("Currency", C)]),
    "machine sensors": ([("sensor_id", I), ("reading_time", D), ("temperature_c", N), ("vibration", N), ("pressure", N), ("failure", B)],
                        [("device id", I), ("measured at", D), ("temp celsius", N), ("vibration level", N), ("pressure bar", N), ("machine failed", B)]),
    "hospital visits": ([("patient_ref", I), ("admission_date", D), ("discharge_date", D), ("ward", C), ("diagnosis_code", C), ("readmitted", B)],
                        [("Patient Number", I), ("Admitted On", D), ("Discharged On", D), ("Hospital Ward", C), ("Diagnosis", C), ("Readmission", B), ("Age Band", C)]),
    "support tickets": ([("ticket_id", I), ("opened_at", D), ("closed_at", D), ("priority", C), ("channel", C), ("agent_team", C)],
                        [("case number", I), ("created date", D), ("resolved date", D), ("ticket priority", C), ("contact channel", C), ("support team", C)]),
    "shop orders": ([("order_id", I), ("order_date", D), ("product_sku", C), ("quantity", N), ("unit_price", N), ("discount", N)],
                    [("OrderNo", I), ("OrderedOn", D), ("SKU", C), ("Qty", N), ("PricePerUnit", N), ("DiscountPercent", N), ("Store", C)]),
    "employees": ([("employee_id", I), ("hire_date", D), ("department", C), ("salary", N), ("job_title", C), ("left_company", B)],
                  [("staff number", I), ("start date", D), ("department name", C), ("annual salary", N), ("position", C), ("resigned", B)]),
    "shipments": ([("shipment_id", I), ("ship_date", D), ("delivery_date", D), ("carrier", C), ("weight_kg", N), ("delayed", B)],
                  [("Tracking Number", I), ("Shipped On", D), ("Delivered On", D), ("Carrier Name", C), ("Parcel Weight", N), ("Late Delivery", B)]),
    "weather": ([("station", C), ("observed_on", D), ("rainfall_mm", N), ("wind_speed", N), ("humidity", N), ("sunshine_hours", N)],
                [("weather station", C), ("date", D), ("rain mm", N), ("wind kmh", N), ("relative humidity", N), ("temperature", N)]),
    "loans": ([("loan_id", I), ("application_date", D), ("loan_amount", N), ("interest_rate", N), ("credit_score", N), ("defaulted", B)],
              [("Loan Number", I), ("Applied On", D), ("Amount Borrowed", N), ("Interest Rate Percent", N), ("Credit Rating", N), ("Default", B)]),
    "energy use": ([("meter_id", I), ("read_date", D), ("kwh", N), ("tariff", C), ("building", C)],
                   [("electricity meter", I), ("reading date", D), ("energy kwh", N), ("tariff name", C), ("building name", C), ("floor area", N)]),
}
UNRELATED = {
    "music library": [("track_title", T), ("artist", C), ("duration_seconds", N), ("genre", C), ("release_year", N)],
    "football matches": [("home_team", C), ("away_team", C), ("home_goals", N), ("away_goals", N), ("match_day", D)],
    "recipes": [("recipe", T), ("cooking_minutes", N), ("calories", N), ("cuisine", C), ("vegetarian", B)],
    "stars": [("star_name", T), ("magnitude", N), ("distance_parsecs", N), ("constellation", C)],
}

# A second calibration set, added after it showed that the first alone gave a threshold that was too low
_WIDE = [(f"{part}_{measure}", N) for part in ("engine", "gearbox", "brake", "battery", "cabin", "axle", "pump", "filter")
         for measure in ("temperature", "pressure", "wear", "hours", "faults", "voltage")]
MORE_PAIRS = {
    "flights": ([("flight_no", I), ("departure_time", D), ("arrival_time", D), ("airline", C), ("distance_km", N), ("cancelled", B)],
                [("Flight Number", I), ("Departure", D), ("Arrival", D), ("Carrier Airline", C), ("Distance", N), ("Was Cancelled", B), ("Aircraft", C)]),
    "exam results": ([("student_id", I), ("exam_date", D), ("subject", C), ("score", N), ("passed", B)],
                     [("Student Number", I), ("Date of Exam", D), ("Course Subject", C), ("Exam Score", N), ("Pass", B), ("School", C)]),
    "property sales": ([("listing_id", I), ("listed_on", D), ("bedrooms", N), ("floor_area", N), ("asking_price", N), ("sold", B)],
                       [("Listing Ref", I), ("Listing Date", D), ("Number of Bedrooms", N), ("Living Area", N), ("Price Asked", N), ("Is Sold", B)]),
    "website visits": ([("session_id", I), ("visit_start", D), ("pages_viewed", N), ("device", C), ("campaign", C), ("converted", B)],
                       [("Session Key", I), ("Visit Date", D), ("Page Views", N), ("Device Type", C), ("Marketing Campaign", C), ("Conversion", B)]),
    "vehicle fleet, wide": ([("vehicle_id", I), ("inspected_on", D), *_WIDE],
                            [("Vehicle Number", I), ("Inspection Date", D), *((f"{n} avg".replace("_", " ").title(), k) for n, k in _WIDE[6:]), ("depot", C)]),
}

# Judged once with the threshold already fixed, and never used to choose it
HELD_OUT = {
    "crop yields": ([("field_id", I), ("harvest_date", D), ("crop", C), ("yield_tonnes", N), ("fertilizer_kg", N), ("irrigated", B)],
                    [("Field Code", I), ("Harvested On", D), ("Crop Type", C), ("Yield", N), ("Fertilizer Used", N), ("Irrigation", B)]),
    "library loans": ([("copy_id", I), ("borrowed_on", D), ("returned_on", D), ("book_title", T), ("branch", C), ("overdue", B)],
                      [("Copy Barcode", I), ("Borrow Date", D), ("Return Date", D), ("Title of Book", T), ("Library Branch", C), ("Is Overdue", B)]),
    "mobile plans": ([("subscriber_id", I), ("plan", C), ("minutes_used", N), ("data_gb", N), ("monthly_charge", N), ("churned", B)],
                     [("Subscriber No", I), ("Tariff Plan", C), ("Call Minutes", N), ("Data Usage GB", N), ("Charge per Month", N), ("Churn", B)]),
    "blood tests": ([("sample_id", I), ("taken_at", D), ("glucose", N), ("cholesterol", N), ("hemoglobin", N), ("abnormal", B)],
                    [("Sample Number", I), ("Sample Date", D), ("Glucose Level", N), ("Total Cholesterol", N), ("Haemoglobin", N), ("Abnormal Result", B)]),
    "restaurant orders": ([("table_no", N), ("ordered_at", D), ("dish", C), ("portions", N), ("tip", N), ("waiter", C)],
                          [("Table", N), ("Order Time", D), ("Dish Name", C), ("Number of Portions", N), ("Tip Amount", N), ("Served By", C)]),
    "road accidents": ([("report_id", I), ("accident_date", D), ("road_type", C), ("vehicles_involved", N), ("injuries", N), ("weather", C)],
                       [("Police Report", I), ("Date of Accident", D), ("Type of Road", C), ("Vehicle Count", N), ("Injured People", N), ("Weather Conditions", C)]),
}
