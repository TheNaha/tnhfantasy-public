import { Slider as RadixSlider } from 'radix-ui';
import clsx from 'clsx';

export function Slider({
    value,
    defaultValue,
    onValueChange,
    min = 0,
    max = 100,
    step = 1,
    disabled = false,
    ariaLabel,
    className,
}) {
    const arrVal = value !== undefined ? (Array.isArray(value) ? value : [value]) : undefined;
    const arrDef = defaultValue !== undefined ? (Array.isArray(defaultValue) ? defaultValue : [defaultValue]) : undefined;

    return (
        <RadixSlider.Root
            value={arrVal}
            defaultValue={arrDef}
            onValueChange={(vals) => {
                if (!onValueChange) return;
                onValueChange(Array.isArray(value) ? vals : vals[0]);
            }}
            min={min}
            max={max}
            step={step}
            disabled={disabled}
            className={clsx(
                'relative flex w-full touch-none select-none items-center py-2.5 cursor-pointer',
                disabled && 'opacity-45 pointer-events-none',
                className
            )}
        >
            <RadixSlider.Track className="relative h-1.5 w-full grow overflow-hidden rounded-full bg-[var(--atelier-border-strong)]">
                <RadixSlider.Range className="absolute h-full rounded-full bg-[var(--atelier-accent)]" />
            </RadixSlider.Track>
            <RadixSlider.Thumb
                aria-label={ariaLabel}
                className="block h-4 w-4 rounded-full border border-[var(--atelier-border-strong)] bg-[var(--atelier-text)] shadow-md transition-transform duration-150 hover:scale-110 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--atelier-accent)]"
            />
        </RadixSlider.Root>
    );
}

export default Slider;
