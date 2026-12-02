import sqlite3

connection = sqlite3.connect("tablets.db")
rows = connection.execute(
    "select username, email from users where email like ?", ("%patient%",)
).fetchall()
print("patients:", rows)
rows = connection.execute("select patient_id, used from invite_links").fetchall()
print("invites:", rows)
