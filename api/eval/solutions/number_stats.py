numbers = []
while True:
    line = input()
    if line == "done":
        break
    numbers.append(float(line))
print("Total:", sum(numbers))
print("Count:", len(numbers))
print("Average:", sum(numbers) / len(numbers))
