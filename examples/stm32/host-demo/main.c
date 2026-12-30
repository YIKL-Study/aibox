/* Native PC build/debug demonstration. Never flash this into an MCU. */
volatile int counter = 7;

int add(int value)
{
    return value + counter;
}

int main(void)
{
    return add(4) == 11 ? 0 : 1;
}
