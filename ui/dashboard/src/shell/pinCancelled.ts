/** The user closed the PIN dialog: the change was not made, and that is not an error. */
export class PinCancelled extends Error {
  constructor() {
    super('PIN entry cancelled');
    this.name = 'PinCancelled';
  }
}
