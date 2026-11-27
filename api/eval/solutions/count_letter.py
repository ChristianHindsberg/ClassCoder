def count_letter(word, letter):
    total = 0
    for ch in word.lower():
        if ch == letter.lower():
            total = total + 1
    return total


word = input()
letter = input()
print(count_letter(word, letter))
