import polars as pl
import logging

import polars_talib as plta

logger = logging.getLogger(__name__)


class IndicatorFactory:
    def __init__(self, df, params=None):
        """
        Initialize with polars DataFrame and optional parameter dictionary
        for technical indicators.
        Args:
            df: DataFrame with OHLCV data
            params: Dictionary of parameters for each indicator
        """
        self.df = df.clone()
        # Parse and organize parameters to handle multiple indicators of same type
        self.params = (
            self._parse_indicator_params(params)
            if params
            else self._get_default_params()
        )

    def _parse_indicator_params(self, params):
        """
        Parse indicator parameters to handle multiple indicators of the same type
        with different parameters (e.g., ema_5, ema_10, sma_20, sma_50)

        Args:
            params: List of indicator parameter dictionaries

        Returns:
            Dictionary with properly keyed indicators
        """
        parsed_params = {}
        logger.info(
            f" DEBUG:IndicatorFactory._parse_indicator_params: Params type: {type(params)}"
        )
        logger.info(
            f" DEBUG:IndicatorFactory._parse_indicator_params: Parsing indicator parameters: {params}"
        )
        for indicator_name, indicator_params in params.items():
            # Handle indicators that need period-based naming (e.g., EMA, SMA)
            # This allows for multiple instances, like ema_5, ema_20
            if (
                indicator_name.lower() in ["ema", "sma"]
                and "period" in indicator_params
            ):
                period = indicator_params.get("period")
                key = f"{indicator_name.lower()}_{period}"
                parsed_params[key] = indicator_params
            else:
                # For other indicators, use the name as is
                parsed_params[indicator_name.lower()] = indicator_params

        return parsed_params

    def _get_default_params(self):
        """Get default parameters for indicators"""
        return {
            "sma_20": {"period": 20},
            "ema_20": {"period": 20},
            "rsi": {"period": 14},
            "macd": {"fast_period": 12, "slow_period": 26, "signal_period": 9},
            "bbands": {"period": 20, "std": 2},
            "atr": {"period": 14},
            "adx": {"period": 14},
            "obv": {},  # No parameters needed
            "mfi": {"period": 14},
            "cci": {"period": 20},
            "vwap": {"period": 5},
        }

    def calculate_sma(self, period):
        """
        Calculate Simple Moving Average (SMA)

        Args:
            period: Period for SMA
        """
        return pl.col("close").ta.sma(period).alias(f"sma_{period}")

    def calculate_ema(self, period):
        """
        Calculate Exponential Moving Average (EMA)

        Args:
            period: Period for EMA
        """
        return pl.col("close").ta.ema(period).alias(f"ema_{period}")

    def calculate_rsi(self, period):
        """
        Calculate Relative Strength Index (RSI)

        Args:
            period: Period for RSI
        """
        return pl.col("close").ta.rsi(period).alias("rsi")

    def calculate_macd(self, fast_period=12, slow_period=26, signal_period=9):
        """
        Calculate Moving Average Convergence Divergence (MACD).

        Returns a DataFrame transformer callable so that the three-step
        calculation (MACD line → signal → histogram) can be applied
        sequentially without depending on polars-talib struct field names.

        Produces columns: macd_line, macd_signal, macd_hist
        (and their _prev variants via _calculate_previous_values).
        """
        def _compute(df: pl.DataFrame) -> pl.DataFrame:
            # Step 1: MACD line = EMA(fast) − EMA(slow)
            # ewm_mean(span=N) uses alpha = 2/(N+1), matching TA-Lib EMA.
            df = df.with_columns(
                (
                    pl.col("close").ewm_mean(span=fast_period, adjust=False)
                    - pl.col("close").ewm_mean(span=slow_period, adjust=False)
                ).alias("macd_line")
            )
            # Step 2: Signal line = EMA(macd_line, signal_period)
            df = df.with_columns(
                pl.col("macd_line")
                .ewm_mean(span=signal_period, adjust=False)
                .alias("macd_signal")
            )
            # Step 3: Histogram = macd_line − macd_signal
            df = df.with_columns(
                (pl.col("macd_line") - pl.col("macd_signal")).alias("macd_hist")
            )
            return df

        return _compute

    def calculate_bollinger_bands(self, period, std):
        """
        Calculate Bollinger Bands

        Args:
            period: Period for Bollinger Bands
            std: Standard deviation multiplier
        """
        # Bollinger Bands returns a struct with upper, middle, and lower bands.
        # Compute as struct first, then unnest to avoid Polars grouped-expression shape errors.
        struct_expr = pl.col("close").ta.bbands(period, std).alias("_bbands_struct")
        return (
            "_bbands_struct",
            struct_expr,
            {
                "upperband": "bb_upper",
                "middleband": "bb_middle",
                "lowerband": "bb_lower",
            },
        )

    def calculate_atr(self, period):
        """
        Calculate Average True Range (ATR)

        Args:
            period: Period for ATR
        """
        return plta.atr(
            pl.col("high"), pl.col("low"), pl.col("close"), timeperiod=period
        ).alias("atr")

    def calculate_adx(self, period):
        """
        Calculate Average Directional Index (ADX)

        Args:
            period: Period for ADX
        """
        return plta.adx(
            pl.col("high"), pl.col("low"), pl.col("close"), timeperiod=period
        ).alias("adx")

    def calculate_obv(self):
        """
        Calculate On Balance Volume (OBV)
        """
        return plta.obv(pl.col("close"), pl.col("volume")).alias("obv")

    def calculate_mfi(self, period):
        """
        Calculate Money Flow Index (MFI)

        Args:
            period: Period for MFI
        """
        return plta.mfi(
            pl.col("high"),
            pl.col("low"),
            pl.col("close"),
            pl.col("volume"),
            timeperiod=period,
        ).alias("mfi")

    def calculate_cci(self, period):
        """
        Calculate Commodity Channel Index (CCI)

        Args:
            period: Period for CCI
        """
        return plta.cci(
            pl.col("high"), pl.col("low"), pl.col("close"), timeperiod=period
        ).alias("cci")

    def calculate_vwap(self, period):
        """
        Calculate Volume Weighted Average Price (VWAP)

        Args:
            period: Period for VWAP (for rolling window)
        """
        # VWAP is typically calculated as (price * volume) / volume over a period
        # Using a rolling window approach
        return (
            (pl.col("close") * pl.col("volume")).rolling_sum(
                window_size=period, min_periods=1
            )
            / pl.col("volume").rolling_sum(window_size=period, min_periods=1)
        ).alias("vwap_calc")

    def calculate_indicators(self):
        """
        Calculate all technical indicators using parameters from self.params
        """
        # Dictionary mapping indicator names to their calculation methods
        indicator_methods = {
            "sma": lambda params: self.calculate_sma(params["period"]),
            "ema": lambda params: self.calculate_ema(params["period"]),
            "rsi": lambda params: self.calculate_rsi(params["period"]),
            "macd": lambda params: self.calculate_macd(
                params.get("fast_period", params.get("fast", 12)),
                params.get("slow_period", params.get("slow", 26)),
                params.get("signal_period", params.get("signal", 9)),
            ),
            "bbands": lambda params: self.calculate_bollinger_bands(
                params["period"], params["std"]
            ),
            "atr": lambda params: self.calculate_atr(params["period"]),
            "adx": lambda params: self.calculate_adx(params["period"]),
            "obv": lambda params: self.calculate_obv(),
            "mfi": lambda params: self.calculate_mfi(params["period"]),
            "cci": lambda params: self.calculate_cci(params["period"]),
            "vwap": lambda params: self.calculate_vwap(params["period"]),
        }

        # Collect simple (scalar) expressions, struct-based indicators, and
        # DataFrame-transformer callables separately.
        # Struct-returning indicators (BBands) must be applied in their own
        # with_columns step to avoid Polars ShapeError when mixing grouped
        # struct expressions with other grouped expressions.
        # Transformer callables (MACD) allow sequential multi-step calculations
        # where later columns depend on earlier ones being materialised first.
        simple_expressions = []
        struct_indicators = []   # list of (tag, struct_expr, field_rename_map)
        df_transformers = []     # list of (df: pl.DataFrame) -> pl.DataFrame

        # Process each indicator
        for indicator_key, indicator_params in self.params.items():
            # Extract the base indicator name (e.g., 'ema' from 'ema_5')
            base_name = (
                indicator_key.split("_")[0] if "_" in indicator_key else indicator_key
            )

            if base_name in indicator_methods:
                result = indicator_methods[base_name](indicator_params)
                # Struct-returning indicators return a tuple (tag, expr, field_map)
                if callable(result):
                    df_transformers.append(result)
                elif isinstance(result, tuple) and len(result) == 3:
                    struct_indicators.append(result)
                elif isinstance(result, list):
                    simple_expressions.extend(result)
                else:
                    simple_expressions.append(result)

        # 1. Apply simple (scalar) expressions one by one so a single
        #    indicator that returns 0-length (data too short for its lookback)
        #    doesn't break the whole batch.
        for expr in simple_expressions:
            try:
                self.df = self.df.with_columns(expr)
            except Exception as e:
                logger.warning(
                    f"Skipping indicator expression (data may be too short): {e}"
                )

        # 2. Apply each struct indicator: add struct column, unnest fields, drop temp
        for temp_col, struct_expr, field_map in struct_indicators:
            try:
                self.df = self.df.with_columns(struct_expr)
                # Extract each field from the struct and rename
                for src_field, alias in field_map.items():
                    self.df = self.df.with_columns(
                        pl.col(temp_col).struct.field(src_field).alias(alias)
                    )
                self.df = self.df.drop(temp_col)
            except Exception as e:
                logger.warning(
                    f"Skipping struct indicator '{temp_col}' (data may be too short): {e}"
                )
                if temp_col in self.df.columns:
                    self.df = self.df.drop(temp_col)

        # 3. Apply DataFrame transformers (e.g. MACD: sequential EWM steps)
        for transformer in df_transformers:
            try:
                self.df = transformer(self.df)
            except Exception as e:
                logger.warning(
                    f"Skipping DataFrame transformer indicator (data may be too short): {e}"
                )

        if simple_expressions or struct_indicators or df_transformers:
            self.df = self._calculate_previous_values()
        return self.df

    def _calculate_previous_values(self) -> pl.DataFrame:
        """
        Get all the previous values for close + indicator columns
        """
        result_df = self.df.clone()
        exclude_cols = [
            "open",
            "high",
            "low",
            "trade_count",
            "vwap",
            "symbol",
        ]  # don't get prev values
        prev_col_list = [col for col in result_df.columns if col not in exclude_cols]

        # Create expressions for all previous value columns
        prev_expressions = []
        for col in prev_col_list:
            if col in result_df.columns:
                prev_expressions.append(pl.col(col).shift(1).alias(f"{col}_prev"))

        # Apply all shift operations at once
        if prev_expressions:
            result_df = result_df.with_columns(prev_expressions)

        return result_df

    def get_indicators(self) -> pl.DataFrame:
        """
        Main method to calculate all indicators and return the enhanced DataFrame
        """
        # calculate_indicators already calls _calculate_previous_values
        return self.calculate_indicators()
